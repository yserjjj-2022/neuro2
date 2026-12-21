"""Unit-тесты RequestEnvironment и ResultCarrier (S9, срез 2).

Проверяют семантику ``time_result`` (простой = 1, ``open_request`` → 0),
сегмент ``tool_result`` шины (вектор в ``u(t)``, ``result_in_bus``),
переносчик текста и ``reset``.
"""

from __future__ import annotations

from src.host.request_environment import RequestEnvironment
from src.host.result_carrier import ResultCarrier


class TestResultCarrier:
    def test_empty(self) -> None:
        carrier = ResultCarrier()
        assert carrier.result is None
        assert carrier.text == ""

    def test_put_and_clear(self) -> None:
        carrier = ResultCarrier()
        carrier.put("get_current_time", "12:00", 5)
        assert carrier.result is not None
        assert carrier.text == "12:00"
        assert carrier.result.affordance == "get_current_time"
        assert carrier.result.tick == 5
        carrier.clear()
        assert carrier.result is None
        assert carrier.text == ""


class TestRequestEnvironment:
    def test_idle_time_result_is_one(self) -> None:
        env = RequestEnvironment()
        facts = env.observe()
        assert facts["request_open"] == 0.0
        assert facts["time_result"] == 1.0
        assert facts["request_closed"] == 0.0
        assert env.time_result is True
        assert env.request_open is False

    def test_open_request_resets_time_result(self) -> None:
        env = RequestEnvironment()
        env.open_request(tick=0)
        facts = env.observe()
        assert facts["request_open"] == 1.0
        assert facts["time_result"] == 0.0
        assert env.time_result is False

    def test_submit_result_and_bus_segment(self) -> None:
        env = RequestEnvironment(result_dim=4, result_hold_ticks=1)
        env.open_request(tick=0)
        env.submit_result(
            "12:00", (0.1, 0.2, 0.3, 0.4), tick=1, affordance="get_current_time"
        )
        # Текст — в переносчике, time_result := 1; в шину ещё не попало.
        assert env.carrier.text == "12:00"
        assert env.time_result is True
        assert env.result_in_bus is False
        # Вектор в шине на следующем тике → result_in_bus := 1.
        signal = env.read(2, 0.0)
        assert list(signal.data) == [0.1, 0.2, 0.3, 0.4]
        assert env.result_in_bus is True
        # На тике включения время держится result_hold_ticks (1) → дальше нули.
        signal2 = env.read(3, 0.0)
        assert list(signal2.data) == [0.0, 0.0, 0.0, 0.0]

    def test_read_same_tick_is_zeros(self) -> None:
        env = RequestEnvironment(result_dim=2, result_hold_ticks=1)
        env.open_request(tick=0)
        env.submit_result("12:00", (1.0, 0.0), tick=1)
        signal = env.read(1, 0.0)
        assert list(signal.data) == [0.0, 0.0]
        assert env.result_in_bus is False

    def test_request_closed_requires_bus_and_reply(self) -> None:
        env = RequestEnvironment(result_dim=2, result_hold_ticks=1)
        env.open_request(tick=0)
        env.submit_result("12:00", (1.0, 0.0), tick=1)
        env.read(2, 0.0)
        assert env.result_in_bus is True
        assert env.request_closed is False
        env.mark_reply_spoken()
        assert env.request_closed is True
        facts = env.observe()
        assert facts["reply_spoken"] == 1.0
        assert facts["request_closed"] == 1.0

    def test_reset_clears_request_and_result(self) -> None:
        env = RequestEnvironment(result_dim=2, result_hold_ticks=1)
        env.open_request(tick=0)
        env.submit_result("12:00", (1.0, 0.0), tick=1)
        env.read(2, 0.0)
        env.mark_reply_spoken()
        env.reset()
        assert env.request_open is False
        assert env.time_result is True
        assert env.result_in_bus is False
        assert env.reply_spoken is False
        assert env.carrier.text == ""
        assert env.last_close_reason == "reset"

    def test_close_request_reason(self) -> None:
        env = RequestEnvironment()
        env.open_request(tick=0)
        env.close_request(reason="ttl")
        assert env.request_open is False
        assert env.time_result is True
        assert env.last_close_reason == "ttl"

    def test_probe_fn_wrapper_submits_result(self) -> None:
        from src.mcp.probe import Affordance, ProbeObservation

        env = RequestEnvironment(result_dim=2, result_hold_ticks=1)
        env.open_request(tick=0)
        env.read(0, 0.0)  # current_tick = 0

        def fake_probe(affordance: Affordance) -> ProbeObservation:
            return ProbeObservation(data=(0.5, 0.5), text="12:00")

        wrapped = env.probe_fn(fake_probe)
        obs = wrapped(Affordance("get_current_time", env.category))
        assert isinstance(obs, ProbeObservation)
        assert obs.text == "12:00"
        assert env.carrier.text == "12:00"
        assert env.carrier.result is not None
        assert env.carrier.result.affordance == "get_current_time"
        assert env.time_result is True

    def test_probe_fn_empty_observation_not_submitted(self) -> None:
        from src.mcp.probe import Affordance, ProbeObservation

        env = RequestEnvironment()
        env.open_request(tick=0)

        def empty_probe(affordance: Affordance) -> ProbeObservation:
            return ProbeObservation()

        wrapped = env.probe_fn(empty_probe)
        wrapped(Affordance("get_current_time", env.category))
        assert env.carrier.text == ""
        assert env.time_result is False

    def test_bad_params(self) -> None:
        import pytest

        with pytest.raises(ValueError):
            RequestEnvironment(result_dim=0)
        with pytest.raises(ValueError):
            RequestEnvironment(result_hold_ticks=-1)
        with pytest.raises(ValueError):
            RequestEnvironment(request_ttl_ticks=0)


class TestRequestEnvironmentLifecycle:
    """TTL и флаги deferred-жизненного цикла (S9, срез 3, SPEC §8.1)."""

    def test_ttl_expires_request(self) -> None:
        env = RequestEnvironment(request_ttl_ticks=3)
        env.open_request(tick=0)
        env.read(1, 0.0)
        env.read(2, 0.0)
        assert env.request_open is True
        env.read(3, 0.0)  # 3 тика с открытия → TTL истёк
        assert env.request_open is False
        assert env.time_result is True
        assert env.request_closed is False
        assert env.last_close_reason == "ttl"
        assert env.last_expired is True
        assert env.request_dropped is False

    def test_observe_also_checks_ttl(self) -> None:
        env = RequestEnvironment(request_ttl_ticks=2)
        env.open_request(tick=0)
        env.read(1, 0.0)
        assert env.observe()["request_open"] == 1.0
        env.read(2, 0.0)
        assert env.observe()["request_open"] == 0.0
        assert env.observe()["time_result"] == 1.0

    def test_open_request_resets_expired(self) -> None:
        env = RequestEnvironment(request_ttl_ticks=1)
        env.open_request(tick=0)
        env.read(1, 0.0)
        assert env.last_expired is True
        env.open_request(tick=2)
        assert env.last_expired is False
        assert env.request_open is True

    def test_successful_request_not_expired_by_ttl(self) -> None:
        """Успешный (озвученный) запрос не просрочивается по TTL."""
        env = RequestEnvironment(request_ttl_ticks=3)
        env.open_request(tick=0)
        env.submit_result("12:00", (1.0, 0.0, 0.0, 0.0), tick=1)
        env.read(2, 0.0)
        assert env.result_in_bus is True
        env.mark_reply_spoken()
        env.read(30, 0.0)
        assert env.request_open is True
        assert env.last_expired is False
        assert env.last_close_reason == ""
        assert env.carrier.text == "12:00"
        assert env.request_closed is True

    def test_reset_marks_dropped(self) -> None:
        env = RequestEnvironment()
        env.open_request(tick=0)
        env.reset()
        assert env.request_open is False
        assert env.time_result is True
        assert env.last_close_reason == "reset"
        assert env.request_dropped is True

    def test_reset_without_open_request_not_dropped(self) -> None:
        env = RequestEnvironment()
        env.reset()
        assert env.request_dropped is False
        assert env.last_close_reason == ""

    def test_deferred_flags_and_recovery(self) -> None:
        env = RequestEnvironment()
        env.open_request(tick=0)
        env.mark_deferred(notice=True)
        assert env.deferred_notice is True
        assert env.deferred_recovered is False
        env.submit_result("12:00", (1.0, 0.0, 0.0, 0.0), tick=1)
        assert env.deferred_recovered is True
        # Новый запрос сбрасывает флаги deferred.
        env.open_request(tick=2)
        assert env.deferred_notice is False
        assert env.deferred_recovered is False

    def test_submit_without_deferred_not_recovered(self) -> None:
        env = RequestEnvironment()
        env.open_request(tick=0)
        env.submit_result("12:00", (1.0, 0.0, 0.0, 0.0), tick=1)
        assert env.deferred_recovered is False
