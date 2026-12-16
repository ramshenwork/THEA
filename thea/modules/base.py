from __future__ import annotations

from ..model import Reading


def shift_times(obj, delta: float, names) -> None:
    """Move timestamps held in these attributes by `delta` seconds. Handles a plain
    number, a dict of numbers, and a dict of tuples whose last item is the time."""
    for n in names:
        v = getattr(obj, n, None)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            setattr(obj, n, v + delta)
        elif isinstance(v, dict):
            for k, x in list(v.items()):
                if isinstance(x, (int, float)) and not isinstance(x, bool):
                    v[k] = x + delta
                elif isinstance(x, tuple) and x and isinstance(x[-1], (int, float)):
                    v[k] = (*x[:-1], x[-1] + delta)


class Module:
    """One capability. Gets every reading, a tick every few seconds, and the hub."""

    name = "module"
    TIMES: tuple[str, ...] = ()     # attributes holding timestamps (moved on a clock jump)

    def shift(self, delta: float) -> None:
        shift_times(self, delta, self.TIMES)

    def __init__(self, hub):
        self.hub = hub
        self.home = hub.home

    def on_reading(self, r: Reading) -> None:
        pass

    def tick(self, now: float) -> None:
        pass

    def status(self) -> dict:
        return {}
