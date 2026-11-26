"""Keep heavy catalog sync jobs from competing for one Render process's RAM."""

from threading import Lock
from typing import Optional


class SyncCoordinator:
    def __init__(self) -> None:
        self._lock = Lock()
        self._active: Optional[str] = None

    def active(self) -> Optional[str]:
        return self._active

    def claim(self, name: str) -> bool:
        if not self._lock.acquire(blocking=False):
            return False
        self._active = name
        return True

    def release(self, name: str) -> None:
        if self._active == name:
            self._active = None
            self._lock.release()


sync_coordinator = SyncCoordinator()
