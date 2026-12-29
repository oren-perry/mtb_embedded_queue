"""Lyrics from LRCLIB (free, no key); time-synced when the database has them."""
import logging
import re

import aiohttp

from . import store

log = logging.getLogger(__name__)
API = "https://lrclib.net/api"
HEADERS = {"User-Agent": "office-jukebox/0.1"}
_STAMP = re.compile(r"\[(\d+):(\d+(?:\.\d+)?)\]")
_NOISE = re.compile(r"\s*[(\[][^)\]]*\b(official|video|audio|lyrics?|remaster(ed)?|hd|hq)\b[^)\]]*[)\]]", re.I)
NONE = {"synced": None, "plain": None}


def parse_lrc(text):
    lines = []
    for raw in text.splitlines():
        stamps = _STAMP.findall(raw)
        words = _STAMP.sub("", raw).strip()
        lines += [{"t": int(m) * 60 + float(s), "text": words} for m, s in stamps]
    return sorted(lines, key=lambda line: line["t"])


def _result(rec):
    synced = parse_lrc(rec.get("syncedLyrics") or "")
    return {"synced": synced or None, "plain": rec.get("plainLyrics") or None}


async def _fetch(track):
    title = _NOISE.sub("", track["title"]).strip() or track["title"]
    artist = track["artist"].split(",")[0].strip()
    duration = track["duration"] or 0
    async with aiohttp.ClientSession(headers=HEADERS, timeout=aiohttp.ClientTimeout(total=12)) as http:
        if artist and duration:
            params = {"track_name": title, "artist_name": artist, "duration": str(int(duration))}
            if track["album"]:
                params["album_name"] = track["album"]
            async with http.get(API + "/get", params=params) as resp:
                if resp.status == 200:
                    found = _result(await resp.json())
                    if found["synced"]:
                        return found
        params = {"track_name": title, "artist_name": artist} if artist else {"q": title}
        async with http.get(API + "/search", params=params) as resp:
            resp.raise_for_status()
            records = await resp.json()
    # Timing only fits a recording of the same length; plain text fits any.
    close = [r for r in records if duration and abs((r.get("duration") or 0) - duration) <= 3]
    for rec in close:
        if rec.get("syncedLyrics"):
            return _result(rec)
    for rec in close + records:
        if rec.get("plainLyrics"):
            return {"synced": None, "plain": rec["plainLyrics"]}
    return NONE


async def get(track):
    cached = store.get_lyrics(track["id"], max_age=30 * 86400)
    if cached and (cached["synced"] or cached["plain"]):
        return cached
    # A miss is remembered for a day, then looked up again.
    if store.get_lyrics(track["id"], max_age=86400) is not None:
        return NONE
    try:
        found = await _fetch(track)
    except Exception as exc:
        log.warning("lyrics lookup failed for %s: %s", track["title"], exc)
        return NONE
    store.put_lyrics(track["id"], found)
    return found
