"""Fault injection used to reproduce the failure scenario (slow or failing node).

Enabled only when FAULT_INJECTION_ENABLED=1. The /admin/fault endpoint is
served on the node port only; the proxy never forwards /admin paths.
"""
import random
import threading
import time


class InjectedFault(Exception):
    pass


class FaultState:
    def __init__(self):
        self._lock = threading.Lock()
        self.delay_ms = 0
        self.error_rate = 0.0

    def set(self, delay_ms: int, error_rate: float) -> None:
        if delay_ms < 0 or delay_ms > 60_000 or not 0.0 <= error_rate <= 1.0:
            raise ValueError("delayMs must be 0..60000 and errorRate 0..1")
        with self._lock:
            self.delay_ms = delay_ms
            self.error_rate = error_rate

    def snapshot(self) -> dict:
        with self._lock:
            return {"delayMs": self.delay_ms, "errorRate": self.error_rate}

    def apply(self, rng=random.random) -> None:
        state = self.snapshot()
        if state["delayMs"]:
            time.sleep(state["delayMs"] / 1000)
        if state["errorRate"] and rng() < state["errorRate"]:
            raise InjectedFault()
