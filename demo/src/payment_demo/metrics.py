"""Request durations by outcome, measured for Prometheus."""

import time
from contextlib import contextmanager
from typing import TYPE_CHECKING

from prometheus_client import CollectorRegistry, Histogram, make_asgi_app

if TYPE_CHECKING:
    from collections.abc import Callable, Generator


class RequestDurations:
    """How long requests took, counted separately for those that succeeded and those that failed."""

    def __init__(self, name: str, description: str, *, success: str, failure: str) -> None:
        # Its own registry, because the library's default one is shared by the whole process.
        self._registry = CollectorRegistry()
        durations = Histogram(name, description, ["outcome"], registry=self._registry)
        # Created now, so both start at 0. Otherwise Prometheus would miss the first failures.
        self._successes = durations.labels(success)
        self._failures = durations.labels(failure)

    @contextmanager
    def measure(self) -> Generator[None]:
        """Record how long the block takes: as a failure if it raises anything, else a success."""
        started = time.perf_counter()
        outcome = self._failures
        try:
            yield
            outcome = self._successes
        finally:
            outcome.observe(time.perf_counter() - started)

    def endpoint(self) -> Callable:
        """Return the ASGI app that serves the measurements to Prometheus."""
        return make_asgi_app(self._registry)
