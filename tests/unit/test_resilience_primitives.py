from proxy.balancer import RoundRobinBalancer, Upstream
from proxy.circuit_breaker import CLOSED, HALF_OPEN, OPEN, CircuitBreaker
from proxy.retry import backoff_delay


class FakeClock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


def test_breaker_opens_after_threshold_and_recovers_through_half_open():
    clock = FakeClock()
    breaker = CircuitBreaker(failure_threshold=3, reset_timeout_s=5, clock=clock)
    breaker.record_failure()
    breaker.record_failure()
    assert breaker.state == CLOSED and breaker.allow_request()
    breaker.record_failure()
    assert breaker.state == OPEN and not breaker.allow_request()

    clock.now += 5
    assert breaker.state == HALF_OPEN
    assert breaker.allow_request()  # the single probe
    assert not breaker.allow_request()  # no second probe in parallel
    breaker.record_success()
    assert breaker.state == CLOSED and breaker.allow_request()


def test_breaker_failed_probe_reopens():
    clock = FakeClock()
    breaker = CircuitBreaker(failure_threshold=1, reset_timeout_s=2, clock=clock)
    breaker.record_failure()
    clock.now += 2
    assert breaker.allow_request()
    breaker.record_failure()
    assert breaker.state == OPEN and breaker.times_opened == 2
    clock.now += 1
    assert not breaker.allow_request()


def test_breaker_success_resets_consecutive_failures():
    breaker = CircuitBreaker(failure_threshold=3)
    for _ in range(10):
        breaker.record_failure()
        breaker.record_failure()
        breaker.record_success()
    assert breaker.state == CLOSED


def test_breaker_release_frees_probe_slot():
    clock = FakeClock()
    breaker = CircuitBreaker(failure_threshold=1, reset_timeout_s=1, clock=clock)
    breaker.record_failure()
    clock.now += 1
    assert breaker.allow_request()
    breaker.release()
    assert breaker.allow_request()


def _nodes(n=3, threshold=3):
    return [Upstream(f"dw{i}", f"http://dw{i}", CircuitBreaker(threshold)) for i in range(1, n + 1)]


def test_round_robin_order():
    balancer = RoundRobinBalancer(_nodes())
    assert [balancer.pick().name for _ in range(7)] == ["dw1", "dw2", "dw3", "dw1", "dw2", "dw3", "dw1"]


def test_round_robin_skips_unhealthy_open_and_excluded():
    nodes = _nodes(threshold=1)
    balancer = RoundRobinBalancer(nodes)
    nodes[1].healthy = False
    assert [balancer.pick().name for _ in range(4)] == ["dw1", "dw3", "dw1", "dw3"]
    nodes[2].breaker.record_failure()  # opens dw3
    assert [balancer.pick().name for _ in range(2)] == ["dw1", "dw1"]
    assert balancer.pick(frozenset({"dw1"})) is None


def test_backoff_is_bounded_and_jittered():
    assert backoff_delay(1, 0.05, 0.4, rng=lambda: 1.0) == 0.05
    assert backoff_delay(3, 0.05, 0.4, rng=lambda: 1.0) == 0.2
    assert backoff_delay(10, 0.05, 0.4, rng=lambda: 1.0) == 0.4
    assert backoff_delay(10, 0.05, 0.4, rng=lambda: 0.0) == 0.0
