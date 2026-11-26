"""In-process worker loop. It runs only while this process is alive."""

from threading import Event, Thread
import logging

from backend.automation.center import AutomationCenter


log = logging.getLogger(__name__)


class Supervisor:
    def __init__(self, center: AutomationCenter, *, interval: float = 0.2, limit: int = 8):
        if interval <= 0:
            raise ValueError("interval must be positive")
        self.center = center
        self.interval = interval
        self.limit = limit
        self._stop = Event()
        self._thread: Thread | None = None

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self.running:
            return
        self._stop.clear()
        self._thread = Thread(target=self._loop, name="ik5-automation-supervisor", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=3)
        self._thread = None

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                done = self.center.tick(self.limit)
                if done["count"]:
                    log.info("automation supervisor ran %s job(s)", done["count"])
            except Exception:
                log.exception("automation supervisor tick failed")
            self._stop.wait(self.interval)
