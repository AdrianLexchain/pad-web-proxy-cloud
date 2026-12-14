"""Round-robin load balancer that skips unhealthy nodes and open circuits."""
from dataclasses import dataclass, field

from proxy.circuit_breaker import CircuitBreaker


@dataclass
class Upstream:
    name: str
    url: str
    breaker: CircuitBreaker
    healthy: bool = True
    requests: int = 0
    failures: int = 0
    last_error: str | None = field(default=None)

    def describe(self) -> dict:
        return {
            "name": self.name,
            "url": self.url,
            "healthy": self.healthy,
            "circuit": self.breaker.state,
            "circuitOpenedTimes": self.breaker.times_opened,
            "requests": self.requests,
            "failures": self.failures,
            "lastError": self.last_error,
        }


class RoundRobinBalancer:
    def __init__(self, upstreams: list[Upstream]):
        if not upstreams:
            raise ValueError("at least one upstream is required")
        self.upstreams = upstreams
        self._next = 0

    def pick(self, exclude: frozenset[str] = frozenset()) -> Upstream | None:
        """Next node in round-robin order that is healthy and whose circuit allows traffic.

        `exclude` holds nodes already tried for this request (a retry goes to
        another node). Only the returned node consumes a half-open probe slot.
        """
        count = len(self.upstreams)
        for offset in range(count):
            index = (self._next + offset) % count
            node = self.upstreams[index]
            if node.name in exclude or not node.healthy:
                continue
            if node.breaker.allow_request():
                self._next = (index + 1) % count
                return node
        return None
