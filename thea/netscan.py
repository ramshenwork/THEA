"""
Home Wi-Fi presence: which registered phones are on the network right now.

Runs on the hub. It never logs into the router (Jio and Airtel routers have no
usable interface for this), so it works with any router: it wakes devices
with a quick probe of the local subnet, then reads the hub's own neighbour
table (`ip neigh` on Linux, `arp -an` on macOS).

Phones must keep a fixed "private Wi-Fi address" for the home network, and
the hub must be on the main Wi-Fi (not a guest network with isolation).
"""

from __future__ import annotations

import ipaddress
import platform
import re
import socket
import subprocess
from concurrent.futures import ThreadPoolExecutor

MAC = re.compile(r"([0-9a-f]{1,2}(?::[0-9a-f]{1,2}){5})", re.I)
IP = re.compile(r"\(?(\d+\.\d+\.\d+\.\d+)\)?")


def norm_mac(mac: str) -> str:
    return ":".join(p.zfill(2) for p in mac.lower().split(":"))


def local_subnet() -> ipaddress.IPv4Network:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 9))          # no packet is sent; picks the LAN interface
        ip = s.getsockname()[0]
    finally:
        s.close()
    return ipaddress.ip_network(f"{ip}/24", strict=False)


def _poke(ip: str) -> None:
    """A UDP packet makes the OS resolve the device's address (ARP) without root."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.sendto(b"", (ip, 9))
    except OSError:
        pass


def wake(subnet: ipaddress.IPv4Network | None = None, workers: int = 64) -> None:
    subnet = subnet or local_subnet()
    with ThreadPoolExecutor(workers) as pool:
        list(pool.map(_poke, (str(h) for h in subnet.hosts())))


def parse_neighbours(text: str) -> dict[str, str]:
    """mac -> ip from `arp -an` or `ip neigh` output; incomplete entries skipped."""
    out: dict[str, str] = {}
    for line in text.splitlines():
        if "incomplete" in line.lower() or "FAILED" in line:
            continue
        m, i = MAC.search(line), IP.search(line)
        if m and i:
            mac = norm_mac(m.group(1))
            if mac not in ("ff:ff:ff:ff:ff:ff", "00:00:00:00:00:00") \
                    and not mac.startswith("01:00:5e"):
                out[mac] = i.group(1)
    return out


def neighbours() -> dict[str, str]:
    cmd = ["ip", "neigh"] if platform.system() == "Linux" else ["arp", "-an"]
    text = subprocess.run(cmd, capture_output=True, text=True, timeout=10).stdout
    return parse_neighbours(text)


def scan(subnet: ipaddress.IPv4Network | None = None) -> dict[str, str]:
    wake(subnet)
    return neighbours()
