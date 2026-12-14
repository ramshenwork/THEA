from __future__ import annotations

from ..model import Reading


class Module:
    """One capability. Gets every reading, a tick every few seconds, and the hub."""

    name = "module"

    def __init__(self, hub):
        self.hub = hub
        self.home = hub.home

    def on_reading(self, r: Reading) -> None:
        pass

    def tick(self, now: float) -> None:
        pass

    def status(self) -> dict:
        return {}
