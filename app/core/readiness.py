"""Cached runtime readiness; HTTP readers never perform dependency I/O."""

import asyncio
from datetime import datetime, timezone
import logging
from threading import Lock
import time


logger = logging.getLogger(__name__)


class ReadinessState:
    max_age_seconds = 30

    def __init__(self, clock=time.monotonic):
        self._lock = Lock()
        self._clock = clock
        self.reset()

    def reset(self):
        with self._lock:
            self._components = {"postgres": False, "redis": False, "qdrant": False}
            self._checked_at = None
            self._checked_monotonic = None

    def update(self, components):
        with self._lock:
            current = {name: bool(components.get(name)) for name in self._components}
            for name, ready in current.items():
                if ready != self._components[name]:
                    logger.info("[Readiness:Changed] component=%s ready=%s", name, ready)
            self._components = current
            self._checked_at = datetime.now(timezone.utc).isoformat()
            self._checked_monotonic = self._clock()

    def report(self):
        with self._lock:
            fresh = self._checked_monotonic is not None and self._clock() - self._checked_monotonic <= self.max_age_seconds
            components = {name: bool(value and fresh) for name, value in self._components.items()}
            return {
                "status": "ready" if all(components.values()) else "not_ready",
                "components": components,
                "checked_at": self._checked_at,
            }

    def snapshot(self):
        return self.report()["components"]

    def ready(self):
        return self.report()["status"] == "ready"


class ReadinessMonitor:
    interval_seconds = 10
    # Include connection setup and schema checks when serverless compute wakes.
    # Keep refresh + sleep below the cached report's freshness window.
    timeout_seconds = 10

    def __init__(self, state, probes=None):
        if probes is None:
            from app.services.readiness_probes import probe_database, probe_qdrant, probe_redis
            probes = {"postgres": probe_database, "redis": probe_redis, "qdrant": probe_qdrant}
        self.state = state
        self.probes = probes
        self._pending = {}
        self._failures = {}

    def _record_failure(self, name, reason, *, error_type="none", sqlstate="none"):
        signature = (reason, error_type, sqlstate)
        previous = self._failures.get(name)
        now = time.monotonic()
        if previous is None or previous[0] != signature or now - previous[1] >= 60:
            # Do not log exception messages, URLs, SQL parameters or credentials.
            logger.warning(
                "[Readiness:ProbeFailed] component=%s reason=%s error_type=%s sqlstate=%s",
                name, reason, error_type, sqlstate,
            )
            self._failures[name] = (signature, now)

    async def _run_probe(self, name, probe):
        try:
            healthy = bool(await asyncio.to_thread(probe))
            if healthy:
                self._failures.pop(name, None)
            else:
                self._record_failure(name, "unhealthy")
            return healthy
        except Exception as exc:
            original = getattr(exc, "orig", exc)
            sqlstate = str(getattr(original, "pgcode", "") or "")
            sqlstate = sqlstate if len(sqlstate) == 5 and sqlstate.isalnum() else "none"
            message = str(original).lower()
            if "unsupported startup parameter" in message:
                reason = "unsupported_startup_parameter"
            elif sqlstate in {"42P01", "42703"}:
                reason = "schema_mismatch"
            elif sqlstate == "57014" or "timeout" in message or "timed out" in message:
                reason = "timeout"
            elif sqlstate == "42501":
                reason = "permission_denied"
            elif sqlstate.startswith("28"):
                reason = "authentication_failed"
            else:
                reason = "probe_error"
            self._record_failure(name, reason, error_type=type(original).__name__, sqlstate=sqlstate)
            return False

    async def _check(self, name, probe):
        # Timed-out threads cannot be killed; do not spawn another until done.
        task = self._pending.get(name)
        if task is None or task.done():
            task = asyncio.create_task(self._run_probe(name, probe))
            self._pending[name] = task
        try:
            return await asyncio.wait_for(asyncio.shield(task), self.timeout_seconds)
        except asyncio.TimeoutError:
            self._record_failure(name, "deadline_exceeded")
            return False

    async def refresh(self):
        names = list(self.probes)
        values = await asyncio.gather(*(self._check(name, self.probes[name]) for name in names))
        self.state.update(dict(zip(names, values)))

    async def run(self):
        try:
            while True:
                await self.refresh()
                await asyncio.sleep(self.interval_seconds)
        finally:
            for task in self._pending.values():
                task.cancel()
            await asyncio.gather(*self._pending.values(), return_exceptions=True)


readiness_state = ReadinessState()
