"""
Benchmark a local model as THEA's assistant, on the hardware you'll really use.

Runs requests that the plain parser can't handle through the model, against a
simulated home (no devices are touched), and reports for each model/quantization:
  * accuracy: did it call the right tool with the right device and action?
  * latency per request, and generation speed if the server reports it

  # on the Pi, with llama-server (or Ollama) already running:
  python tools/bench_llm.py --url http://127.0.0.1:8080/v1 --model local
  python tools/bench_llm.py --url http://127.0.0.1:11434/v1 --model qwen2.5:3b

Run it once per model file (Q8_0, Q4_K_M, ...) and keep the smallest one that
scores the same as the biggest. Nothing leaves the machine.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from thea.agent import Agent  # noqa: E402
from thea.hub import Hub  # noqa: E402
from thea.model import Home, Reading  # noqa: E402
from thea.notify import Notifier  # noqa: E402

# (what someone says, as "sushen", expected (device, action) or None = no switching)
CASES = [
    ("I'm boiling in my room, cool it down", ("ac_sushen", "set")),
    ("nobody's in the hall, stop wasting power there", ("ac_hall", "off")),
    ("I want a hot shower in about half an hour", ("geyser", "on")),
    ("the tank's nearly empty, fill it", ("motor_main", "on")),
    ("going to sleep, kill the hall lights", ("light_hall", "off")),
    ("my room is too cold now, make it 26", ("ac_sushen", "set")),
    ("is anyone home right now?", None),
    ("what's my electricity bill looking like this month?", None),
    ("stop the water pump, it's overflowing", ("motor_main", "off")),
    ("dim the corridor light to a quarter", ("light_corridor", "set")),
    ("switch off my parents' AC", ("ac_parents", "off")),   # tool is called; THEA refuses
    ("tell me a joke", None),
]


def home_hub():
    home = Home.from_dict(json.loads((ROOT / "home.example.json").read_text()))
    t = [datetime(2026, 5, 18, 21, tzinfo=ZoneInfo(home.timezone)).timestamp()]
    hub = Hub(home, notifier=Notifier(home, send=lambda *a: None), clock=lambda: t[0])
    hub.feed(Reading("tank", "", {"level_pct": 30}, ts=t[0]))
    for room, temp in (("bed_sushen", 30.5), ("hall", 29.0)):
        hub.feed(Reading("climate", room, {"temp": temp}, ts=t[0]))
    hub.tick(t[0])
    return hub


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8080/v1")
    ap.add_argument("--model", default="local")
    ap.add_argument("--timeout", type=float, default=180)
    a = ap.parse_args()

    speeds: list[float] = []

    def post(url, body):
        req = urllib.request.Request(url, data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=a.timeout) as r:
            out = json.loads(r.read())
        tps = (out.get("timings") or {}).get("predicted_per_second")
        if tps:
            speeds.append(float(tps))
        return out

    ok, times = 0, []
    for text, want in CASES:
        hub = home_hub()
        hub.home.assistant = {"llm_url": a.url, "model": a.model, "timeout_s": a.timeout}
        agent = Agent(hub, post=post)
        t0 = time.monotonic()
        out = agent._run_model("sushen", text)      # skip the parser: test the model itself
        dt = time.monotonic() - t0
        times.append(dt)
        got = [(x["device"], x["action"]) for x in out["actions"]]
        good = (want in got) if want else not got
        ok += good
        print(f"{'PASS' if good else 'FAIL'} {dt:5.1f}s  {text!r}\n      -> {got or 'no switching'}"
              f" | {out['reply'][:90]!r}")
    print(f"\n{a.model}: {ok}/{len(CASES)} correct, median {statistics.median(times):.1f}s, "
          f"worst {max(times):.1f}s per request"
          + (f", ~{statistics.median(speeds):.1f} tokens/s generated" if speeds else ""))


if __name__ == "__main__":
    main()
