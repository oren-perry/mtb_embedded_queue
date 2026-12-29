"""Music source: YouTube Music for search/metadata/radio, yt-dlp for the audio."""
import asyncio
import collections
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
# The latest downloads that needed another source or found none, for whoever looks after the
# jukebox from afar (they are part of the published state).
problems = collections.deque(maxlen=6)
# Another upload counts as the same song when its length is this close to the wanted one.
SAME_LENGTH_S = 8
# SoundCloud is mostly covers, which run a little longer or shorter than the record.
SOUNDCLOUD_LENGTH_S = 3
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


def _linked(vid):
    """The one video a link points at. The catalogue describes it when it is a song there; for
    any other video it answers with unrelated songs, and the video's own details are used."""
    try:
        listed = _tracks(_ytm().get_watch_playlist(videoId=vid, limit=1)["tracks"][:1])
    except Exception:
        listed = []
    if listed and listed[0]["id"] == vid:
        return listed
    details = _ytm().get_song(vid).get("videoDetails") or {}
    if details.get("videoId") != vid:
        return []
    return _tracks([{"videoId": vid, "title": details.get("title"), "artists": [{"name": details.get("author")}],
                     "duration_seconds": int(details.get("lengthSeconds") or 0),
                     "thumbnails": (details.get("thumbnail") or {}).get("thumbnails")}])


def search(query, limit=6):
    """Songs matching free text; a YouTube link or video id resolves to that video."""
    match = _URL_ID.search(query)
    if match:
        return _linked(match.group(1))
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


async def download(track, elsewhere=False):
    """Local audio file for a track, fetching it when it is not cached. With `elsewhere`, a
    track YouTube will not hand over is taken from another upload of the same song, or from
    SoundCloud."""
    vid = track["id"]
    path = cached(vid)
    if path:
        path.touch()
        return path
    task = _downloads.get(vid)
    if task is None:
        task = _downloads[vid] = asyncio.create_task(_download(track, elsewhere))
        # Reading the exception here keeps asyncio quiet when every waiter has gone away.
        task.add_done_callback(lambda t: (_downloads.pop(vid, None), t.cancelled() or t.exception()))
    return await asyncio.shield(task)


async def _yt_dlp(*args, timeout=240):
    """Run yt-dlp; returns (exit code, stdout, last part of stderr)."""
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "yt_dlp", "--quiet", "--no-warnings", *args,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        return 1, "", "download timed out"
    # The reason is at the start of the last line; what follows it is advice.
    return proc.returncode, out.decode(errors="replace"), err.decode(errors="replace").strip().split("\n")[-1][:300]


# What YouTube refuses the usual way ("confirm you're not a bot") it hands over when asked as
# its music or embedded player. Those only offer a small video with the sound in it, of which
# the sound is kept.
_OTHER_PLAYERS = ("--extractor-args", "youtube:player_client=web_music,web_embedded",
                  "--format", "bestaudio/worst[abr>=90]/worst[height>=360]/best", "--extract-audio")


async def _fetch(vid, url=None, other_players=False):
    """Download a video's audio, or with `url` what is at that address in its place, into the
    cache under the video's id."""
    how = _OTHER_PLAYERS if other_players else ("--format", "bestaudio/best")
    # yt-dlp works in a folder of its own: its half-written and intermediate files must not
    # pass for the finished song, which appears in the cache in one step.
    work = config.CACHE_DIR / "incoming" / vid
    shutil.rmtree(work, ignore_errors=True)
    try:
        code, _, err = await _yt_dlp(
            "--no-playlist", *how, "--output", str(work / f"{vid}.%(ext)s"),
            "--", url or f"https://www.youtube.com/watch?v={vid}")
        done = [p for p in work.glob(vid + ".*") if p.suffix not in (".part", ".ytdl")] if code == 0 else []
        if len(done) != 1:
            return None, err or "download failed"
        path = config.CACHE_DIR / done[0].name
        done[0].replace(path)
        return path, ""
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _is_song(track, text, length, within=SAME_LENGTH_S):
    """Whether something named `text` and `length` seconds long is this track's song: the
    title's and artist's words are all there, it is as long, and it is no other rendition."""
    have = set(_words(text))
    wanted = _words(track["title"], core=True) + _words(track["artist"])
    asked = set(_words(f"{track['title']} {track['artist']}"))
    return (all(w in have for w in wanted) and not (have & _RENDITIONS) - asked
            and abs(length - track["duration"]) <= within)


def _other_uploads(track):
    """Other YouTube uploads of the same song, the nearest in length first."""
    text = f"{track['artist']} {track['title']}"
    found = search(text) + _tracks(_ytm().search(text, filter="videos", limit=8))[:8]
    found = {t["id"]: t for t in found
             if t["id"] != track["id"] and _is_song(track, f"{t['title']} {t['artist']}", t["duration"])}
    return sorted(found.values(), key=lambda t: abs(t["duration"] - track["duration"]))[:3]


async def _on_soundcloud(track):
    """Addresses of SoundCloud uploads of the same song, the nearest in length first."""
    code, out, _ = await _yt_dlp(
        "--flat-playlist", "--print", "%(duration)s\t%(url)s\t%(uploader)s %(title)s",
        f"scsearch10:{track['artist']} {track['title']}", timeout=40)
    found = []
    for line in out.splitlines() if code == 0 else ():
        length, _, rest = line.partition("\t")
        url, _, text = rest.partition("\t")
        try:
            length = float(length)
        except ValueError:
            continue
        if _is_song(track, text, length, within=SOUNDCLOUD_LENGTH_S):
            found.append((abs(length - track["duration"]), url))
    return [url for _, url in sorted(found)[:2]]


async def _download(track, elsewhere):
    vid = track["id"]
    path, error = await _fetch(vid)
    if not path:
        path, _ = await _fetch(vid, other_players=True)
    if path:
        _evict(keep=path)
        return path
    if not await online():
        raise RuntimeError(error)
    # Still failing while the internet is up usually means YouTube changed and yt-dlp is behind.
    if await _upgrade_downloader():
        path, _ = await _fetch(vid)
        if path:
            return path
    source = None
    if elsewhere and track.get("title") and track.get("artist") and track.get("duration"):
        try:
            for other in await asyncio.to_thread(_other_uploads, track):
                path, _ = await _fetch(vid, f"https://www.youtube.com/watch?v={other['id']}", other_players=True)
                if path:
                    source = f"YouTube upload {other['id']}"
                    break
            else:
                for url in await _on_soundcloud(track):
                    path, _ = await _fetch(vid, url)
                    if path:
                        source = "SoundCloud"
                        break
        except Exception as exc:
            log.warning("looking for %s elsewhere failed: %s", track["title"], exc)
    problems.append({"at": round(time.time()), "id": vid, "title": track.get("title", ""),
                     "error": error[:200], "got": source})
    if source is None:
        raise RuntimeError(error)
    log.info("%s came from %s after YouTube said: %s", track["title"], source, error)
    _evict(keep=path)
    return path


async def online():
    try:
        timeout = aiohttp.ClientTimeout(total=6)
        async with aiohttp.ClientSession(timeout=timeout, trust_env=True) as http:
            async with http.head("https://music.youtube.com/", allow_redirects=False):
                return True
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
        return False


async def keep_downloader_fresh():
    """Install the newest yt-dlp once a day; YouTube changes often and an old one stops working."""
    while True:
        await asyncio.sleep(300)
        await _upgrade_downloader()
        await asyncio.sleep(24 * 3600)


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
