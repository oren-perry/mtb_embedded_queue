"""The box's own settings: which audio output plays, and Bluetooth speakers.

Talks to PulseAudio through pactl and to BlueZ through bluetoothctl, so it needs nothing
beyond what a desktop image already has. On a machine without them every list is empty.
"""
import asyncio
import json
import logging
import re
import shutil

from . import config

log = logging.getLogger(__name__)
MAC = re.compile(r"^(?:[0-9A-F]{2}:){5}[0-9A-F]{2}$")
SETTINGS = config.DATA_DIR / "settings.json"
REFRESH_SECONDS = 15
SCAN_SECONDS = 12


async def _run(*args, timeout=30):
    """Run a command; returns (ok, output). A missing tool counts as a failure."""
    if shutil.which(args[0]) is None:
        return False, ""
    proc = await asyncio.create_subprocess_exec(
        *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        return False, "timed out"
    return proc.returncode == 0, out.decode(errors="replace")


def _kind(sink):
    name = sink.lower()
    return "bluetooth" if name.startswith("bluez") else "hdmi" if "hdmi" in name else "analog"


class System:
    def __init__(self, on_change):
        self.on_change = on_change
        self.outputs = []
        self.bluetooth = {"available": False, "scanning": False, "devices": []}
        self.message = ""
        self.wanted = self._load()
        self._lock = asyncio.Lock()

    def _load(self):
        try:
            return json.loads(SETTINGS.read_text())
        except (OSError, ValueError):
            return {}

    def _save(self):
        SETTINGS.write_text(json.dumps(self.wanted))

    def snapshot(self):
        return {"outputs": self.outputs, "bluetooth": self.bluetooth, "message": self.message}

    def _say(self, text):
        self.message = text
        self.on_change()

    # ---- reading the current state -------------------------------------------

    async def _read_outputs(self):
        ok, out = await _run("pactl", "--format=json", "list", "sinks")
        ok2, default = await _run("pactl", "get-default-sink")
        try:
            sinks = json.loads(out) if ok else []
        except ValueError:
            sinks = []
        return [{"id": s["name"], "label": s.get("description") or s["name"], "kind": _kind(s["name"]),
                 "active": ok2 and s["name"] == default.strip()} for s in sinks]

    async def _read_bluetooth(self):
        ok, out = await _run("bluetoothctl", "list")
        if not ok or "Controller" not in out:
            return {"available": False, "scanning": self.bluetooth["scanning"], "devices": []}
        _, out = await _run("bluetoothctl", "devices")
        devices = []
        for line in out.splitlines():
            parts = line.split(" ", 2)
            if len(parts) < 3 or parts[0] != "Device" or not MAC.match(parts[1]):
                continue
            _, info = await _run("bluetoothctl", "info", parts[1])
            paired, connected = "Paired: yes" in info, "Connected: yes" in info
            # Devices that announce no name are phones and beacons, not speakers.
            unnamed = parts[2].replace("-", ":").upper() == parts[1]
            if paired or not unnamed:
                devices.append({"mac": parts[1], "name": parts[2], "paired": paired, "connected": connected,
                                "audio": "audio" in info.lower()})
        devices.sort(key=lambda d: (not d["connected"], not d["paired"], not d["audio"], d["name"].lower()))
        return {"available": True, "scanning": self.bluetooth["scanning"], "devices": devices[:20]}

    async def refresh(self):
        outputs, bluetooth = await self._read_outputs(), await self._read_bluetooth()
        if outputs != self.outputs or bluetooth != self.bluetooth:
            self.outputs, self.bluetooth = outputs, bluetooth
            self.on_change()

    async def watch(self):
        """Keep the lists fresh, and return to the chosen output or speaker when it reappears."""
        first = True
        while True:
            try:
                await self.refresh()
                if first:
                    # A sink left muted by an earlier desktop session would make the jukebox silent.
                    for output in self.outputs:
                        if output["active"]:
                            await _run("pactl", "set-sink-mute", output["id"], "0")
                    first = False
                if not self._lock.locked():
                    await self._restore()
            except Exception:
                log.exception("system watch failed")
            await asyncio.sleep(REFRESH_SECONDS)

    async def _restore(self):
        speaker = self.wanted.get("speaker")
        if speaker and self.bluetooth["available"]:
            known = {d["mac"]: d for d in self.bluetooth["devices"]}
            if speaker in known and known[speaker]["paired"] and not known[speaker]["connected"]:
                await _run("bluetoothctl", "--timeout", "8", "connect", speaker, timeout=12)
        wanted = self.wanted.get("output")
        current = next((o["id"] for o in self.outputs if o["active"]), None)
        if wanted and wanted != current and any(o["id"] == wanted for o in self.outputs):
            await self._use(wanted)
            await self.refresh()

    # ---- changing it ----------------------------------------------------------------

    async def _use(self, sink):
        ok, out = await _run("pactl", "set-default-sink", sink)
        await _run("pactl", "set-sink-mute", sink, "0")
        _, inputs = await _run("pactl", "list", "short", "sink-inputs")
        for line in inputs.splitlines():
            await _run("pactl", "move-sink-input", line.split()[0], sink)
        return ok

    async def set_output(self, sink):
        async with self._lock:
            if not any(o["id"] == sink for o in self.outputs):
                return self._say("That output is not available right now.")
            if await self._use(sink):
                self.wanted["output"] = sink
                if _kind(sink) != "bluetooth":
                    self.wanted.pop("speaker", None)
                self._save()
                self.message = ""
            else:
                self.message = "Could not switch the output."
            await self.refresh()
            self.on_change()

    async def bt_scan(self):
        if self.bluetooth["scanning"] or not self.bluetooth["available"]:
            return
        self.bluetooth = {**self.bluetooth, "scanning": True}
        self._say("Searching for Bluetooth devices…")
        try:
            await _run("bluetoothctl", "--timeout", str(SCAN_SECONDS), "scan", "on", timeout=SCAN_SECONDS + 5)
        finally:
            self.bluetooth = {**self.bluetooth, "scanning": False}
            self.message = ""
            await self.refresh()
            self.on_change()

    async def bt_connect(self, mac):
        if not MAC.match(mac):
            return
        async with self._lock:
            self._say("Connecting…")
            _, info = await _run("bluetoothctl", "info", mac)
            if "Paired: yes" not in info:
                await _run("bluetoothctl", "--agent", "NoInputNoOutput", "--timeout", "25", "pair", mac, timeout=30)
            await _run("bluetoothctl", "trust", mac)
            await _run("bluetoothctl", "--timeout", "15", "connect", mac, timeout=20)
            sink = None
            for _ in range(10):
                await asyncio.sleep(1)
                outputs = await self._read_outputs()
                sink = next((o["id"] for o in outputs if mac.replace(":", "_") in o["id"]), None)
                if sink:
                    break
            if sink:
                await self._use(sink)
                self.wanted.update(output=sink, speaker=mac)
                self._save()
                self.message = ""
            else:
                self.message = "Could not connect. Put the speaker in pairing mode and try again."
            await self.refresh()
            self.on_change()

    async def bt_disconnect(self, mac, forget=False):
        if not MAC.match(mac):
            return
        async with self._lock:
            if self.wanted.get("speaker") == mac:
                self.wanted.pop("speaker", None)
                self.wanted.pop("output", None)
                self._save()
            await _run("bluetoothctl", "remove" if forget else "disconnect", mac)
            self.message = ""
            await self.refresh()
            self.on_change()
