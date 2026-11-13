"""Process-local startup readiness state."""

from threading import Lock
from typing import Dict


class ReadinessState:
    def __init__(self) -> None:
        self._lock = Lock()
        self._components: Dict[str, bool] = {
            "postgres": False,
            "redis": False,
            "qdrant": False,
        }

    def set(self, component: str, ready: bool) -> None:
        with self._lock:
            self._components[component] = bool(ready)

    def snapshot(self) -> Dict[str, bool]:
        with self._lock:
            return dict(self._components)

    def ready(self) -> bool:
        return all(self.snapshot().values())


readiness_state = ReadinessState()
