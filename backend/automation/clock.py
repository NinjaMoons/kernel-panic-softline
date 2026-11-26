"""Injectable clock. Production uses wall time; tests freeze it."""

from datetime import datetime, timedelta, timezone


def iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")


class Clock:
    def __init__(self, start: datetime | None = None):
        if start is not None and start.tzinfo is None:
            raise ValueError("clock must be timezone-aware")
        self._frozen = start

    def now(self) -> datetime:
        if self._frozen is not None:
            return self._frozen
        return datetime.now(timezone.utc)

    def advance(self, seconds: float) -> datetime:
        self._frozen = self.now() + timedelta(seconds=seconds)
        return self._frozen

    def iso(self) -> str:
        return iso(self.now())
