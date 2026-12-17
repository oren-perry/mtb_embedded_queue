"""Music source: YouTube Music for search/metadata/radio, yt-dlp for the audio."""
import asyncio
import logging
import re
import shutil
import sys
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor

import aiohttp
from ytmusicapi import YTMusic

from . import config

TRACK_FIELDS = ("id", "title", "artist", "album", "duration", "thumb")
VIDEO_ID = re.compile(r"^[\w-]{11}$")
_URL_ID = re.compile(r"(?:[?&]v=|youtu\.be/|/shorts/|/embed/)([\w-]{11})")

log = logging.getLogger(__name__)
_client = None
_downloads = {}
_upgraded_at = float("-inf")


def _ytm():
    global _client
    if _client is None:
        _client = YTMusic()
    return _client


def _seconds(text):
    total = 0
    for part in str(text or "").split(":"):
        if not part.isdigit():
            return 0
        total = total * 60 + int(part)
    return total


def _track(raw):
    vid = raw.get("videoId")
    if not vid:
        return None
    thumbs = raw.get("thumbnails") or raw.get("thumbnail") or []
    thumb = thumbs[-1]["url"] if thumbs else ""
    return {
        "id": vid,
        "title": raw.get("title") or "",
        "artist": ", ".join(a["name"] for a in raw.get("artists") or [] if a.get("name")),
        "album": (raw.get("album") or {}).get("name") or "",
        "duration": raw.get("duration_seconds") or _seconds(raw.get("length") or raw.get("duration")),
        "thumb": re.sub(r"=w\d+-h\d+.*$", "=w544-h544-l90-rj", thumb),
    }


def _tracks(raws):
    return [t for t in map(_track, raws) if t]


def search(query, limit=6):
    """Songs matching free text; a YouTube link or video id resolves to that video."""
    match = _URL_ID.search(query)
    if match:
        found = _tracks(_ytm().get_watch_playlist(videoId=match.group(1), limit=1)["tracks"][:1])
        if found:
            return found
    return _tracks(_ytm().search(query, filter="songs", limit=limit))[:limit]


def _words(text, core=False):
    """The words of a title or name, without accents or punctuation. `core` also drops what is
    in brackets or after a dash ("(feat. ...)", "- Remastered"), which sources word differently."""
    text = unicodedata.normalize("NFKD", str(text or "")).casefold()
    if core:
        text = re.sub(r"\(.*?\)|\[.*?\]|\s-\s.*$", " ", text) or text
    return re.sub(r"[^\w]+", " ", "".join(c for c in text if not unicodedata.combining(c))).split()


def _latin(text):
    return bool(re.search(r"[a-z]", str(text).casefold()))


# Words that mark another rendition of a song; a track carrying one that was not asked for is
# not the song.
_RENDITIONS = frozenset("""karaoke nightcore tribute cover slowed reverb sped instrumental remix live lofi
    acoustic 8d choreography reaction performed mashup boosted""".split())


def resolve(query, title="", artist="", duration=0):
    """Tracks for a request, best first. With `title` and `artist` (a song picked from the page's
    suggestions) only tracks that are that song, and of them the one closest to `duration`:
    the catalogue's songs by that artist first, then plain YouTube videos, which carry what
    the catalogue lacks; nothing when neither has it. Free text takes a track containing every
    typed word when there is one, else whatever the search puts first."""
    if _URL_ID.search(query):
        return search(query)
    text = f"{artist} {title}" if title else query
    want_title, want_artist = (_words(title, core=True), _words(artist)) if title else (_words(query), [])
    asked = set(_words(text))

    def original(track):
        return not (set(_words(f"{track['title']} {track['artist']}")) & _RENDITIONS) - asked

    def has(words, text):
        have = set(_words(text))
        return all(w in have for w in words)

    def nearest(tracks, within=None):
        if not duration:
            return tracks
        tracks = [t for t in tracks if within is None or abs(t["duration"] - duration) <= within]
        return sorted(tracks, key=lambda t: abs(t["duration"] - duration) > 4)

    songs = search(text)
    if not title:
        good = [t for t in songs if has(want_title, f"{t['title']} {t['artist']}")]
        if not any(map(original, good)):
            videos = _tracks(_ytm().search(text, filter="videos", limit=6))[:6]
            good += [t for t in videos if has(want_title, f"{t['title']} {t['artist']}")]
        return sorted(good, key=lambda t: not original(t)) or songs
    songs = [t for t in songs if original(t) and has(want_title, t["title"])]
    good = nearest([t for t in songs if has(want_artist, t["artist"])])
    if good:
        return good
    videos = _tracks(_ytm().search(text, filter="videos", limit=8))[:8]
    # A video's own title is whatever its uploader typed; it is shown under the song's real name.
    videos = [{**t, "title": title, "artist": artist, "album": ""} for t in videos
              if original(t) and has(want_title + want_artist, f"{t['title']} {t['artist']}")]
    good = nearest(videos, within=20)
    if good:
        return good
    # The artist may be spelled differently there; then only the same length vouches for the song.
    good = nearest(songs, within=4) if duration else songs
    if good:
        return good
    # A title in another script (a Hebrew song the suggestion spells in Latin letters) cannot be
    # compared word by word; there the first result stands.
    first = search(text)[:1]
    if first and _latin(first[0]["title"]) != _latin(title):
        return first
    return sorted(videos, key=lambda t: abs(t["duration"] - duration))


def best_matches(queries):
    """The top song for each query, in the same order; None where nothing was found."""
    def find(query):
        return next(iter(_tracks(_ytm().search(query, filter="songs", limit=1))), None)

    with ThreadPoolExecutor(max_workers=6) as pool:
        return list(pool.map(find, queries))


def station(phrases, each=40):
    """Songs for a radio vibe, without duplicates. A phrase is a search and stands for everything
    it finds; "=..." stands for the best match only (one particular song) and "@<channel id>"
    for all songs of that artist."""
    def find(phrase):
        if phrase.startswith("@"):
            songs = _ytm().get_artist(phrase[1:])["songs"]
            if songs.get("browseId"):
                songs = _ytm().get_playlist(songs["browseId"], limit=300)["tracks"]
            else:
                songs = songs.get("results") or []
            return _tracks(songs)
        if phrase.startswith("="):
            return _tracks(_ytm().search(phrase[1:], filter="songs", limit=1))[:1]
        # A "|" in a title marks keyword-stuffed filler, not a song.
        return [t for t in _tracks(_ytm().search(phrase, filter="songs", limit=each)) if "|" not in t["title"]]

    found = {}
    with ThreadPoolExecutor(max_workers=6) as pool:
        for tracks in pool.map(find, phrases):
            for track in tracks:
                found.setdefault(track["id"], track)
    return list(found.values())


def similar(video_id):
    """Tracks YouTube Music would play after this one."""
    tracks = _ytm().get_watch_playlist(videoId=video_id, radio=True, limit=30)["tracks"]
    return [t for t in _tracks(tracks) if t["id"] != video_id]


def cached(video_id):
    for path in config.CACHE_DIR.glob(video_id + ".*"):
        if path.suffix not in (".part", ".ytdl"):
            return path
    return None


async def download(track):
    """Local audio file for a track, fetching it when it is not cached."""
    vid = track["id"]
    path = cached(vid)
    if path:
        path.touch()
        return path
    task = _downloads.get(vid)
    if task is None:
        task = _downloads[vid] = asyncio.create_task(_download(vid))
        # Reading the exception here keeps asyncio quiet when every waiter has gone away.
        task.add_done_callback(lambda t: (_downloads.pop(vid, None), t.cancelled() or t.exception()))
    return await asyncio.shield(task)


async def _fetch(vid):
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "yt_dlp", "--quiet", "--no-warnings", "--no-playlist",
        "--format", "bestaudio/best", "--output", str(config.CACHE_DIR / "%(id)s.%(ext)s"),
        "--", f"https://www.youtube.com/watch?v={vid}",
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
    try:
        _, err = await asyncio.wait_for(proc.communicate(), 240)
    except asyncio.TimeoutError:
        proc.kill()
        return None, "download timed out"
    path = cached(vid)
    if proc.returncode == 0 and path is not None:
        return path, ""
    return None, err.decode(errors="replace").strip()[-300:] or "download failed"


async def _download(vid):
    # YouTube now and then refuses a first attempt; a second one usually goes through.
    for attempt in (1, 2):
        path, error = await _fetch(vid)
        if path:
            _evict(keep=path)
            return path
        await asyncio.sleep(2)
    # Still failing while the internet is up usually means YouTube changed and yt-dlp is behind.
    if await online() and await _upgrade_downloader():
        path, error = await _fetch(vid)
        if path:
            return path
    raise RuntimeError(error)


async def online():
    try:
        timeout = aiohttp.ClientTimeout(total=6)
        async with aiohttp.ClientSession(timeout=timeout, trust_env=True) as http:
            async with http.head("https://music.youtube.com/", allow_redirects=False):
                return True
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
        return False


async def _upgrade_downloader():
    """Install the newest yt-dlp into the running environment (at most every few hours)."""
    global _upgraded_at
    uv = shutil.which("uv")
    if uv is None or time.monotonic() - _upgraded_at < 6 * 3600:
        return False
    _upgraded_at = time.monotonic()
    log.info("upgrading yt-dlp")
    proc = await asyncio.create_subprocess_exec(
        uv, "sync", "--upgrade-package", "yt-dlp", cwd=config.PROJECT_DIR,
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    try:
        return await asyncio.wait_for(proc.wait(), 300) == 0
    except asyncio.TimeoutError:
        proc.kill()
        return False


def _evict(keep):
    files = sorted((p for p in config.CACHE_DIR.iterdir() if p.is_file()), key=lambda p: p.stat().st_mtime)
    total = sum(p.stat().st_size for p in files)
    for path in files:
        if total <= config.CACHE_MAX_GB * 1e9:
            break
        if path != keep:
            total -= path.stat().st_size
            path.unlink()
