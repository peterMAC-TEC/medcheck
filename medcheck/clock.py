from datetime import datetime, timedelta

class Clock:
    def now(self):
        return datetime.now()

class FakeClock(Clock):
    def __init__(self, start):
        self._now = start
    def now(self):
        return self._now
    def advance(self, minutes=0):
        self._now += timedelta(minutes=minutes)
