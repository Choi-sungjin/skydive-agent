"""Reject old tickets after a stop, even when the user later resumes."""
from threading import Lock


class Gate:
    def __init__(self):
        self.lock = Lock()
        self.generation = 0
        self.enabled = False

    def ready(self):
        with self.lock:
            self.enabled = True

    def invalidate(self):
        with self.lock:
            self.enabled = False
            self.generation += 1

    def snapshot(self):
        with self.lock:
            return self.generation if self.enabled else None

    def allows(self, stamp):
        return stamp is not None and stamp == self.snapshot()
