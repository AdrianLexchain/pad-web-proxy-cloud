"""Circuit breaker per upstream node (closed -> open -> half-open -> closed)."""
import time

CLOSED = "closed"
OPEN = "open"
HALF_OPEN = "half_open"


class CircuitBreaker:
    """Stops sending traffic to a node after `failure_threshold` consecutive failures.

    After `reset_timeout_s` the breaker lets exactly one probe request through
    (half-open). A successful probe closes the circuit, a failed one opens it
    again. The proxy runs on one asyncio event loop, so no lock is needed.
    """

    def __init__(self, failure_threshold: int = 3, reset_timeout_s: float = 5.0, clock=time.monotonic):
        self.failure_threshold = failure_threshold
        self.reset_timeout_s = reset_timeout_s
        self._clock = clock
        self._state = CLOSED
        self._failures = 0
        self._opened_at = 0.0
        self._probe_in_flight = False
        self.times_opened = 0

    @property
    def state(self) -> str:
        if self._state == OPEN and self._clock() - self._opened_at >= self.reset_timeout_s:
            self._state = HALF_OPEN
            self._probe_in_flight = False
        return self._state

    def allow_request(self) -> bool:
        state = self.state
        if state == CLOSED:
            return True
        if state == HALF_OPEN and not self._probe_in_flight:
            self._probe_in_flight = True
            return True
        return False

    def record_success(self) -> None:
        self._state = CLOSED
        self._failures = 0
        self._probe_in_flight = False

    def record_failure(self) -> None:
        if self.state == HALF_OPEN:
            self._open()
            return
        self._failures += 1
        if self._failures >= self.failure_threshold:
            self._open()

    def release(self) -> None:
        """The allowed request ended without a verdict (e.g. it was cancelled)."""
        self._probe_in_flight = False

    def _open(self) -> None:
        self._state = OPEN
        self._opened_at = self._clock()
        self._failures = 0
        self._probe_in_flight = False
        self.times_opened += 1
