"""Audio output: one long-lived mpv process driven over its JSON IPC socket."""
import asyncio
import json
import math
import struct
import wave
from pathlib import Path

PING_HZ, PING_LENGTH, PING_RATE = 40, 1.0, 44100


def write_ping(path, level_db):
    """A second of a low tone at `level_db`, faded in and out so it does not click."""
    peak = 32767 * 10 ** (level_db / 20)
    count = int(PING_LENGTH * PING_RATE)
    fade = PING_RATE // 5
    samples = (peak * min(1, i / fade, (count - i) / fade) * math.sin(2 * math.pi * PING_HZ * i / PING_RATE)
               for i in range(count))
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(PING_RATE)
        out.writeframes(b"".join(struct.pack("<h", round(s)) for s in samples))


class Player:
    def __init__(self, sock, extra_args):
        self.sock = str(sock)
        self.extra_args = extra_args
        self.proc = None
        self._writer = None
        self._pending = {}
        self._seq = 0
        self._end = None

    @property
    def alive(self):
        return self.proc is not None and self.proc.returncode is None and self._writer is not None

    async def start(self, volume):
        await self.close()
        await self._quit_stale()
        Path(self.sock).unlink(missing_ok=True)
        self.proc = await asyncio.create_subprocess_exec(
            "mpv", "--idle=yes", "--no-video", "--no-terminal", "--audio-display=no",
            f"--volume={volume}", f"--input-ipc-server={self.sock}", *self.extra_args)
        for _ in range(100):
            try:
                reader, self._writer = await asyncio.open_unix_connection(self.sock)
                break
            except OSError:
                await asyncio.sleep(0.1)
        else:
            raise ConnectionError("mpv did not open its IPC socket")
        self._reader_task = asyncio.create_task(self._read(reader))

    async def _quit_stale(self):
        """Stop an mpv that outlived an earlier server, so two never play at once."""
        try:
            _, writer = await asyncio.open_unix_connection(self.sock)
        except OSError:
            return
        writer.write(b'{"command": ["quit"]}\n')
        await writer.drain()
        writer.close()
        await asyncio.sleep(0.5)

    async def close(self):
        if self.proc is not None and self.proc.returncode is None:
            self.proc.terminate()
            await self.proc.wait()

    async def _read(self, reader):
        try:
            while line := await reader.readline():
                msg = json.loads(line)
                if "request_id" in msg:
                    fut = self._pending.pop(msg["request_id"], None)
                    if fut is not None and not fut.done():
                        fut.set_result(msg)
                elif msg.get("event") == "end-file" and self._end is not None and not self._end.done():
                    self._end.set_result(msg.get("reason", "eof"))
        finally:
            self._writer = None
            waiting = [*self._pending.values(), self._end]
            self._pending.clear()
            for fut in waiting:
                if fut is not None and not fut.done():
                    fut.set_exception(ConnectionError("mpv exited"))

    async def ping(self, path):
        """Play a short file next to whatever the main player holds, through the same output."""
        proc = await asyncio.create_subprocess_exec(
            "mpv", "--no-video", "--no-terminal", "--audio-display=no", "--volume=100", *self.extra_args, str(path))
        try:
            await asyncio.wait_for(proc.wait(), 15)
        finally:
            if proc.returncode is None:
                proc.kill()

    async def command(self, *args):
        if self._writer is None:
            raise ConnectionError("mpv is not running")
        self._seq += 1
        fut = self._pending[self._seq] = asyncio.get_running_loop().create_future()
        self._writer.write((json.dumps({"command": args, "request_id": self._seq}) + "\n").encode())
        await self._writer.drain()
        msg = await fut
        if msg.get("error") != "success":
            raise RuntimeError(f"mpv {args[0]}: {msg.get('error')}")
        return msg.get("data")

    async def get(self, prop):
        try:
            return await self.command("get_property", prop)
        except RuntimeError:
            return None

    async def play(self, path, paused=False, start=0.0):
        """Play a file to its end, from `start` seconds in; returns mpv's end reason (eof, stop, error)."""
        self._end = asyncio.get_running_loop().create_future()
        await self.command("set_property", "pause", bool(paused))
        await self.command("set_property", "start", f"{start:.1f}" if start else "none")
        await self.command("loadfile", str(path), "replace")
        return await self._end
