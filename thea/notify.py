"""
Alerts go to phones, never to a siren in the home.

* Dedupe: the same alert key is not re-sent while it is still active.
* Escalation: urgent alerts (gas, smoke, leak) repeat until someone acknowledges.
* Channels: ntfy (self-hosted push to the ntfy phone app), a webhook, or the console.
"""

from __future__ import annotations

import json
import logging
import urllib.request
from dataclasses import dataclass, field

from .model import Alert

logger = logging.getLogger(__name__)


@dataclass
class Sent:
    alert: Alert
    to: list[str]
    ts: float
    repeat: int = 0


@dataclass
class _Active:
    alert: Alert
    first_ts: float
    last_ts: float
    repeats: int = 0
    acked: bool = False


class Notifier:
    def __init__(self, home, ntfy_url: str = "", escalate_every_s: float = 120,
                 escalate_max: int = 5, send=None):
        self.home = home
        self.ntfy_url = ntfy_url.rstrip("/")
        self.escalate_every_s = escalate_every_s
        self.escalate_max = escalate_max
        self.active: dict[str, _Active] = {}
        self.sent: list[Sent] = []          # history, newest last (for tests and the dashboard)
        self._send = send or self._deliver

    # -- public ---------------------------------------------------------------
    def alert(self, a: Alert, now: float) -> bool:
        """Send unless the same key is already active. True if sent."""
        cur = self.active.get(a.key)
        if cur and not cur.acked:
            return False
        self.active[a.key] = _Active(a, now, now)
        self._fanout(a, now, 0)
        return True

    def clear(self, key: str, now: float, message: str = "") -> None:
        cur = self.active.pop(key, None)
        if cur and message:
            self._fanout(Alert(key=key + ":clear", title="All clear", message=message,
                               to=cur.alert.to), now, 0)

    def ack(self, key: str) -> bool:
        cur = self.active.get(key)
        if not cur:
            return False
        cur.acked = True
        return True

    def tick(self, now: float) -> None:
        for cur in list(self.active.values()):
            a = cur.alert
            if (a.escalate and not cur.acked and cur.repeats < self.escalate_max
                    and now - cur.last_ts >= self.escalate_every_s):
                cur.repeats += 1
                cur.last_ts = now
                self._fanout(a, now, cur.repeats)

    # -- delivery ---------------------------------------------------------------
    def _fanout(self, a: Alert, now: float, repeat: int) -> None:
        to = a.to or list(self.home.people)
        self.sent.append(Sent(a, to, now, repeat))
        if len(self.sent) > 500:
            del self.sent[:100]
        for pid in to:
            person = self.home.people.get(pid)
            for channel in (person.notify if person else []) or ["console"]:
                try:
                    self._send(channel, a, repeat)
                except Exception as exc:  # one dead channel must not stop the rest
                    logger.warning("notify %s via %s failed: %s", pid, channel, exc)

    def _deliver(self, channel: str, a: Alert, repeat: int) -> None:
        title = a.title + (f" (reminder {repeat})" if repeat else "")
        if channel.startswith("ntfy:") and self.ntfy_url:
            topic = channel.split(":", 1)[1]
            prio = {"urgent": "5", "warn": "4"}.get(a.level, "3")
            req = urllib.request.Request(f"{self.ntfy_url}/{topic}", data=a.message.encode(),
                                         headers={"Title": title, "Priority": prio,
                                                  "Tags": a.level})
            urllib.request.urlopen(req, timeout=5).close()
        elif channel.startswith("webhook:"):
            url = channel.split(":", 1)[1]
            body = json.dumps({"key": a.key, "title": title, "message": a.message,
                               "level": a.level}).encode()
            req = urllib.request.Request(url, data=body,
                                         headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=5).close()
        else:
            logger.warning("ALERT [%s] %s: %s", a.level, title, a.message)
