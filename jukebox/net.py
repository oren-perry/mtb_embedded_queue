"""What the box's network looks like right now: the link it is on, and whether the internet answers.

Reads the link from NetworkManager through nmcli and times one ping to a public address.
On a machine without nmcli only the ping is reported.
"""
import asyncio
import re

from . import config
from .system import _run

OFF = ("unavailable", "unmanaged", "disconnected")
PING_TIME = re.compile(r"time[=<]([\d.]+) ?ms")


async def _link():
    """The link in use as (kind, name, state); wifi is preferred, then a connected cable."""
    ok, out = await _run("nmcli", "-t", "-f", "TYPE,STATE,CONNECTION", "device", "status", timeout=10)
    if not ok:
        return None
    rows = [[part.replace("\\:", ":") for part in re.split(r"(?<!\\):", line, maxsplit=2)]
            for line in out.splitlines() if line.count(":") >= 2]
    for kind, state, name in rows:
        if kind == "wifi" and state not in OFF:
            return "wifi", name, state
    for kind, state, name in rows:
        if kind == "ethernet" and state == "connected":
            return "ethernet", name, state
    return "wifi", "", "not connected"


async def _ping():
    """Milliseconds for one ping to reach the internet and return, or None when nothing answers."""
    ok, out = await _run("ping", "-c", "1", "-W", "2", config.NET_PING_HOST, timeout=5)
    found = PING_TIME.search(out) if ok else None
    return round(float(found.group(1))) if found else None


async def read():
    link, ms = await asyncio.gather(_link(), _ping())
    kind, name, state = link or ("internet", "", "")
    words = [name, state, f"ping {ms} ms" if ms is not None else "no internet"]
    return {"text": f"{kind} - " + ", ".join(w for w in words if w), "online": ms is not None}
