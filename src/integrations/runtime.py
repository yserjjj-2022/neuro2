"""Runtime glue: catalog + MCP clients → probe transport (ADR-0011 §6, Shell).

Turns real MCP clients into a ``ProbeFn`` the effector can call: an affordance
name maps to a (client, tool) pair; the tool's textual output is hashed into a
fixed-dim float vector (the bus speaks numbers, tools speak text).

Kept separate from ``bridges.py`` (Core) because it does I/O.
"""

from __future__ import annotations

import hashlib
import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass, field

from src.core.actuation.compute import classify_reversible
from src.integrations.models import (
    IntegrationKind,
    Provenance,
    StdioTransport,
)
from src.integrations.registry import IntegrationRegistry
from src.mcp.client import MCPClient, MCPClientError
from src.mcp.models import SignalCategory
from src.mcp.probe import Affordance, AffordanceMap, ProbeObservation

logger = logging.getLogger(__name__)

DEFAULT_PROBE_DIM = 4


def hash_text_to_vector(text: str, dim: int = DEFAULT_PROBE_DIM) -> tuple[float, ...]:
    """Детерминированно отобразить текст в вектор ``[0, 1]`` (чистая).

    Использует SHA-256: одинаковый текст → одинаковый вектор, разный — разный.

    Args:
        text: Текстовый вывод тула.
        dim: Размерность вектора (> 0).

    Returns:
        Кортеж длины ``dim`` со значениями в ``[0, 1]``.

    Raises:
        ValueError: Если dim <= 0.
    """
    if dim <= 0:
        raise ValueError(f"dim must be > 0, got {dim}")
    digest = hashlib.sha256(text.encode("utf-8")).digest()
    # Раскладываем байты digest в dim равномерных значений [0, 1].
    values: list[float] = []
    for i in range(dim):
        byte = digest[i % len(digest)]
        values.append(byte / 255.0)
    return tuple(values)


@dataclass(frozen=True)
class ToolRoute:
    """Маршрут аффорданс → вызов MCP-тула (Shell).

    Attributes:
        client: Подключённый MCP-клиент.
        tool: Имя тула на сервере.
        arguments: Аргументы вызова (из ``tool_args`` интеграции).
        reversible: Обратимость действия по ``classify_reversible``
            (доверенный источник + ``readOnlyHint`` без ``destructiveHint``);
            ``False`` → зондирование требует ``ACT_IRREVERSIBLE`` и HITL.
            Дефолт — ``False`` (fail-safe, ADR-0012 §4): маршрут без
            классификации считается необратимым.
    """

    client: MCPClient
    tool: str
    arguments: dict[str, str] = field(default_factory=dict)
    reversible: bool = False


RouteSpec = ToolRoute | tuple[MCPClient, str, dict[str, str]]


def _as_route(route: RouteSpec) -> ToolRoute:
    """Привести запись маршрута к ``ToolRoute`` (3-кортеж — только тесты/legacy).

    Кортеж не несёт классификации обратимости, поэтому маршрут получает
    fail-safe дефолт ``reversible=False`` (ADR-0012 §4).
    """
    if isinstance(route, ToolRoute):
        return route
    client, tool, arguments = route
    return ToolRoute(client=client, tool=tool, arguments=arguments)


class ProbeTransport:
    """ProbeFn поверх реальных MCP-клиентов (Shell).

    Attributes:
        routes: Отображение имя аффорданса → ``ToolRoute``.
        dim: Размерность возвращаемого вектора.
    """

    def __init__(
        self,
        routes: Mapping[str, RouteSpec],
        *,
        dim: int = DEFAULT_PROBE_DIM,
    ) -> None:
        self.routes: dict[str, ToolRoute] = {
            name: _as_route(route) for name, route in routes.items()
        }
        self.dim = dim

    def __call__(self, affordance: Affordance) -> ProbeObservation:
        """Вызвать тул и вернуть наблюдение (вектор + текст; не бросает).

        Args:
            affordance: Аффорданс для зондирования.

        Returns:
            ``ProbeObservation``: вектор ``dim`` (хеш вывода) и текст вывода;
            при отсутствии маршрута/сбое — пустое наблюдение с ``error``
            (причина не теряется; ``ProbeEffector`` → ``success=False``).
        """
        route = self.routes.get(affordance.name)
        if route is None:
            logger.warning("no MCP route for affordance %r", affordance.name)
            return ProbeObservation(
                error=f"no MCP route for affordance {affordance.name!r}"
            )
        try:
            result = route.client.call_tool(route.tool, route.arguments or None)
        except MCPClientError as exc:
            logger.error("probe transport error: %s", exc)
            return ProbeObservation(error=f"transport error: {exc}")
        if not result.success:
            detail = result.text or "tool call failed"
            return ProbeObservation(error=f"tool {route.tool!r} failed: {detail}")
        return ProbeObservation(
            data=hash_text_to_vector(result.text, self.dim),
            text=result.text,
        )

    def affordances(self) -> AffordanceMap:
        """Карта аффордансов по фактическим тулам подключённых серверов.

        Обратимость берётся из ``ToolRoute.reversible`` (``classify_reversible``
        по аннотациям ``tools/list`` и доверию к источнику, T4.0): тул без
        ``readOnlyHint`` или от недоверенного источника не получает
        автономного обращения.

        Returns:
            AffordanceMap с именами реальных тулов.
        """
        return AffordanceMap(
            tuple(
                Affordance(
                    name=name,
                    category=SignalCategory.EXTEROCEPTIVE,
                    reversible=route.reversible,
                    dim=self.dim,
                )
                for name, route in self.routes.items()
            )
        )


def connect_probe_transport(
    registry: IntegrationRegistry,
) -> tuple[ProbeTransport | None, tuple[MCPClient, ...]]:
    """Подключить реальные MCP-клиенты и собрать транспорт зондирования.

    Проходит по включённым TOOL-интеграциям с stdio-транспортом, подключает
    каждую через ``MCPClient``, читает ``tools/list`` и строит маршруты
    аффорданс → (клиент, тул). Сбой подключения отдельного сервера не роняет
    остальные (изоляция).

    Args:
        registry: Реестр интеграций.

    Returns:
        ``(transport, clients)``: транспорт (None, если ни один сервер не
        подключился) и список открытых клиентов для последующего ``close()``.
    """
    routes: dict[str, RouteSpec] = {}
    clients: list[MCPClient] = []
    for spec in registry.enabled():
        if spec.kind is not IntegrationKind.TOOL or not isinstance(
            spec.transport, StdioTransport
        ):
            continue
        client = MCPClient()
        # Наследуем окружение процесса (PATH, UV_*, токены) и накладываем
        # явные переменные интеграции сверху.
        env = dict(os.environ)
        env.update(spec.transport.env)
        try:
            client.connect_stdio(
                spec.transport.command,
                spec.transport.args,
                env,
            )
            tools = client.list_tools()
        except MCPClientError as exc:
            logger.error("integration %r connect failed: %s", spec.name, exc)
            client.close()
            continue
        clients.append(client)
        # Доверенный источник (OFFICIAL) — обязательное условие автономного
        # обращения; аннотации tools/list — второе (T4.0, ADR-0012 §4).
        trusted = spec.provenance is Provenance.OFFICIAL
        for tool in tools:
            if tool.name in routes:
                logger.warning("duplicate tool %r; keeping first", tool.name)
                continue
            routes[tool.name] = ToolRoute(
                client=client,
                tool=tool.name,
                arguments=spec.args_for(tool.name),
                reversible=classify_reversible(tool.annotations, trusted=trusted),
            )
    if not routes:
        return None, tuple(clients)
    return ProbeTransport(routes), tuple(clients)


__all__ = [
    "DEFAULT_PROBE_DIM",
    "ProbeTransport",
    "ToolRoute",
    "connect_probe_transport",
    "hash_text_to_vector",
]
