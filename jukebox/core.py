"""The jukebox itself: request queue, radio fallback and the playback loop."""
import asyncio
import collections
import json
import logging
import random
import shutil
import socket
import time
import uuid
from datetime import datetime

from . import config, lyrics, music, net, store
from .player import Player, write_ping
from .system import System

log = logging.getLogger(__name__)
_PUBLIC = (*music.TRACK_FIELDS, "qid", "requester", "avatar", "source", "note")
STATE_FILE = config.DATA_DIR / "state.json"
# Sound through a Bluetooth speaker arrives about this much later than through a cable.
BLUETOOTH_DELAY = 0.2
MAX_LYRICS_TRIM = 3.0
AUTO = "auto"
# The office's shared playlist: each song with the number of people it came from. "Our picks"
# plays these and songs like them next to people's requests, the widely shared ones more often.
FAVOURITES = (
    ("Bun B You're Everything", 1),
    ("Fleetwood Mac Dreams", 3),
    ("Ice Cube It Was A Good Day", 1),
    ("George Harrison My Sweet Lord", 2),
    ("oskar med k You Don't Need Anyone", 1),
    ("Don Toliver OPPOSITE", 1),
    ("Crowded House Don't Dream It's Over", 3),
    ("HUNTR/X How It's Done", 1),
    ("Scorpions Still Loving You", 2),
    ("Radiohead Creep (Acoustic)", 1),
    ("Metallica One", 2),
    ("The Cranberries Linger", 2),
    ("Anderson .Paak Cordae Days Like This", 1),
    ("Katy Perry The One That Got Away", 1),
    ("System Of A Down Chop Suey!", 2),
    ("AJR Burn the House Down", 1),
    ("Khruangbin Leon Bridges Texas Sun", 2),
    ("Vince Staples Prima Donna", 2),
    ("Death Cab for Cutie Grapevine Fires", 1),
    ("Prince When Doves Cry", 1),
    ("The Game 50 Cent How We Do", 4),
    ("Rihanna Love On The Brain", 2),
    ("2Pac Do For Love", 2),
    ("Elton John Goodbye Yellow Brick Road", 2),
    ("Coolio Gangsta's Paradise", 2),
    ("Future Mask Off", 2),
    ("Charles Bradley Changes", 3),
    ("Walkin Denzel Curry Melt My Eyez", 1),
    ("Al Green Let's Stay Together", 1),
    ("Dexter and The Moonrocks Freakin' Out", 1),
    ("Black Gryph0n Baasik Insane", 1),
    ("Bob Dylan Knockin' On Heaven's Door", 3),
    ("Don Toliver Tiramisu", 1),
    ("Metallica Fade To Black", 2),
    ("Anastacia Left Outside Alone", 1),
    ("The Score Unstoppable", 1),
    ("Royel Otis Linger SiriusXM Session", 3),
    ("Anderson .Paak Cordae Airbender", 1),
    ("The Script Breakeven", 1),
    ("טונה השם ירחם", 1),
    ("Kanye West Good Life", 4),
    ("Gorillaz Feel Good Inc.", 2),
    ("50 Cent In Da Club", 4),
    ("Avenged Sevenfold Nightmare", 2),
    ("Black Sabbath Paranoid", 1),
    ("King Gnu SPECIALZ", 1),
    ("Electric Light Orchestra Mr. Blue Sky", 2),
    ("Tyler, The Creator NEW MAGIC WAND", 1),
    ("Train Hey, Soul Sister", 1),
    ("Queen Killer Queen", 1),
)
# The Guardians of the Galaxy mixtapes, song by song ("=" asks for that one song): the albums on
# YouTube Music are cover versions.
AWESOME_MIX = tuple("=" + song for song in (
    "Blue Swede Hooked on a Feeling", "Raspberries Go All the Way", "Norman Greenbaum Spirit in the Sky",
    "David Bowie Moonage Daydream", "Elvin Bishop Fooled Around and Fell in Love", "10cc I'm Not in Love",
    "The Jackson 5 I Want You Back", "Come and Get Your Love Redbone",
    "The Five Stairsteps O-o-h Child", "Marvin Gaye Tammi Terrell Ain't No Mountain High Enough",
    "Electric Light Orchestra Mr. Blue Sky", "Sweet Fox on the Run", "Aliotta Haynes Jeremiah Lake Shore Drive",
    "Fleetwood Mac The Chain", "Sam Cooke Bring It On Home to Me", "Glen Campbell Southern Nights",
    "George Harrison My Sweet Lord", "Looking Glass Brandy (You're a Fine Girl)",
    "Jay and the Americans Come a Little Bit Closer", "Silver Wham Bam Shang-A-Lang", "Cheap Trick Surrender",
    "Cat Stevens Father and Son", "Parliament Flash Light", "Heart Crazy on You", "Spacehog In the Meantime",
    "Florence + the Machine Dog Days Are Over", "The Flaming Lips Do You Realize??",
    "Earth, Wind & Fire Reasons", "The The This Is the Day", "Radiohead Creep (Acoustic)",
))
# What the radio plays: "auto" follows people's requests, the others are stations built from
# what YouTube Music finds for their search phrases. Stations play only those songs: "similar
# to" lookups wander out of the style.
VIBES = {
    AUTO: ("Our picks", ()),
    "chill": ("Chill", (
        *AWESOME_MIX, "eagles", "van morrison", "fleetwood mac", "cat stevens", "simon & garfunkel",
        "bill withers", "norah jones", "jack johnson")),
    # Anime and game lofi, around Kato: the artist of the playlist this office studies to.
    "lofi": ("Lo-fi", ("@UCuNdz5Z8gaTkcIbI6UWbdPg", "anime lofi", "studio ghibli lofi", "zelda lofi",
                       "pokemon lofi", "lofi girl", "chillhop")),
    "rock": ("Rock", ("classic rock hits", "rock anthems", "alternative rock hits", "90s rock hits", "indie rock hits")),
    "rap": ("Rap", ("hip hop hits", "eminem", "kendrick lamar", "90s hip hop classics", "2000s rap hits")),
    "pop": ("Pop", ("pop hits", "2010s pop hits", "2000s pop hits", "90s pop hits", "dance pop hits")),
    "electronic": ("Electronic", ("electronic dance hits", "daft punk", "the prodigy", "house classics", "the chemical brothers")),
    "synthwave": ("Synthwave", ("synthwave", "retrowave", "the midnight", "carpenter brut", "kavinsky")),
    "metal": ("Metal", ("metallica", "iron maiden", "system of a down", "slipknot", "black sabbath")),
    "jazz": ("Jazz", ("jazz standards", "miles davis", "herbie hancock", "john coltrane", "dave brubeck")),
    "classical": ("Classical", ("mozart", "bach", "chopin", "beethoven", "vivaldi")),
    "80s": ("80s", ("80s hits", "80s rock hits", "80s pop hits", "80s new wave", "80s dance hits")),
    "israeli": ("Israeli", ("להיטים ישראליים", "רוק ישראלי", "משינה", "שלמה ארצי", "הדג נחש")),
}
STATION_REFRESH_S = 86400


# A song cut off by a restart resumes this much before where it stopped, unless it had less than
# the margin left to play.
# A request whose download failed goes to the end of the queue and is tried again this many
# times, this long apart; other songs play meanwhile.
FETCH_RETRIES, FETCH_RETRY_S = 2, 120
RESUME_REWIND = 2.0
RESUME_MARGIN = 10.0
# How often the position of the playing song is saved, for a restart nobody announced.
SAVE_POSITION_S = 10
# How many of the most requested songs the state carries.
PLAYED_SHOWN = 120


def public(item):
    return {k: item.get(k) for k in _PUBLIC}


def _heard(track, recent):
    return track["id"] in recent or store.song_key(track) in recent


def _radio_item(track, note, vibe):
    return {**{k: track.get(k) for k in music.TRACK_FIELDS}, "qid": uuid.uuid4().hex[:8],
            "requester": None, "avatar": None, "source": "radio", "note": note, "vibe": vibe}


def _public_url():
    if config.PUBLIC_URL:
        return config.PUBLIC_URL
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        # Connecting a UDP socket sends nothing; it only selects the outgoing interface.
        probe.connect(("8.8.8.8", 80))
        host = probe.getsockname()[0]
    except OSError:
        host = socket.gethostname()
    finally:
        probe.close()
    return f"http://{host}" + ("" if config.PORT == 80 else f":{config.PORT}")


def _load_state():
    try:
        saved = json.loads(STATE_FILE.read_text())
        return saved if isinstance(saved, dict) else {}
    except (OSError, ValueError):
        return {}


class Jukebox:
    def __init__(self):
        saved = _load_state()
        self.player = Player(config.MPV_SOCKET, config.MPV_ARGS)
        self.queue = [i for i in saved.get("queue", [])
                      if isinstance(i, dict) and i.get("source") == "request" and music.VIDEO_ID.match(str(i.get("id")))]
        # A song that was cut off by a restart (an update, a power cut) carries on where it was.
        interrupted = saved.get("current")
        self._resume = None
        if isinstance(interrupted, dict) and music.VIDEO_ID.match(str(interrupted.get("id"))):
            self._resume = {**interrupted, "vibe": saved.get("vibe")}, float(saved.get("pos") or 0)
        self.current = None
        # The song being downloaded right before it plays, when that takes a moment.
        self.loading = None
        self.radio_next = None
        # A second radio song kept ready behind radio_next, so a skip also starts at once.
        self.radio_spare = None
        # A restart (an update, a power cut) must not start music that somebody paused.
        self.paused = bool(saved.get("paused"))
        self.paused_by = (saved.get("paused_by") or None) if self.paused else None
        self.volume = max(0, min(config.MAX_VOLUME, int(saved.get("volume", config.START_VOLUME))))
        self.radio_enabled = bool(saved.get("radio", True))
        self.vibe = saved.get("vibe") if saved.get("vibe") in VIBES else AUTO
        # Songs of each station that has been used, with the time they were looked up.
        self._stations = {}
        self._favourite_tracks = [], float("-inf")
        self.lyrics_trim = float(saved.get("lyrics_trim", 0.0))
        self.sockets = set()
        # Last drawing report of the TV page: {"fps", "width", "height", "at"}.
        self.tv = None
        # Called (without arguments) after every state change.
        self.listeners = []
        self.net = None
        # Outcomes of remote commands, newest last, for remotes that cannot get a direct reply.
        # "user" is the sender they are meant for, or "*" for everyone.
        self.events = collections.deque(maxlen=8)
        self.system = System(self.changed)
        self._wake = asyncio.Event()
        self._tasks = set()
        self._preparing_radio = False
        self._offline = False
        self._persisted = None
        self.frozen = False
        self._pos = 0.0
        self._pos_at = time.monotonic()

    # ---- state shared with the pages -------------------------------------

    def position(self):
        if self.paused or self.current is None:
            return self._pos
        return self._pos + time.monotonic() - self._pos_at

    def _mark(self, pos):
        self._pos, self._pos_at = pos, time.monotonic()

    def lyrics_offset(self):
        on_bluetooth = any(o["active"] and o["kind"] == "bluetooth" for o in self.system.outputs)
        return config.LYRICS_OFFSET_MS / 1000 + self.lyrics_trim - (BLUETOOTH_DELAY if on_bluetooth else 0)

    def snapshot(self):
        current = None
        if self.current is not None:
            current = {**public(self.current), "lyrics": self.current.get("lyrics") or lyrics.NONE}
        return {
            "current": current,
            "loading": public(self.loading) if self.loading else None,
            "queue": [public(i) for i in self.queue],
            "radio_next": public(self.radio_next) if self.radio_next and not self.queue else None,
            "history": store.recent_plays(8),
            # Lets the remote page put songs people asked for before at the top of its search results.
            "played": [[t["id"], t["title"], t["artist"], t["duration"]] for t in store.most_requested(PLAYED_SHOWN)],
            "pos": self.position(),
            "paused": self.paused,
            "paused_by": self.paused_by,
            "volume": self.volume,
            "max_volume": config.MAX_VOLUME,
            "radio": self.radio_enabled,
            "radio_hours": config.RADIO_HOURS,
            "vibe": self.vibe,
            "vibes": [{"id": key, "name": name} for key, (name, _) in VIBES.items()],
            "lyrics_trim": self.lyrics_trim,
            "system": self.system.snapshot(),
            "version": config.VERSION,
            "tv": self.tv,
            "problems": list(music.problems),
            "disk_free_gb": round(shutil.disk_usage(config.CACHE_DIR).free / 1e9, 1),
            "url": _public_url(),
            "lyrics_offset": self.lyrics_offset(),
        }

    def freeze(self):
        """Save the state as it is now and keep it: the service is stopping."""
        self._persist()
        self.frozen = True

    def _persist(self):
        if self.frozen:
            return
        data = json.dumps({
            "queue": [{**public(i), "round": i.get("round", 0)} for i in self.queue],
            "current": public(self.current) if self.current else None,
            "pos": round(self.position()),
            "volume": self.volume, "paused": self.paused, "paused_by": self.paused_by, "radio": self.radio_enabled, "vibe": self.vibe,
            "lyrics_trim": self.lyrics_trim})
        if data != self._persisted:
            self._persisted = data
            try:
                tmp = STATE_FILE.with_suffix(".tmp")
                tmp.write_text(data)
                tmp.replace(STATE_FILE)
            except OSError as exc:
                log.warning("could not save state: %s", exc)

    def _spawn(self, coro):
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _send(self, msg):
        data = json.dumps(msg)
        for ws in list(self.sockets):
            try:
                await ws.send_str(data)
            except Exception:
                self.sockets.discard(ws)

    def changed(self):
        self._persist()
        self._spawn(self._send({"type": "state", **self.snapshot()}))
        for listener in self.listeners:
            listener()

    def note(self, user, text, ok=True):
        self.events.append({"user": user, "text": text, "ok": ok, "at": time.time()})
        self.changed()

    def toast(self, text, ok=False, seconds=6):
        """Tell everyone watching (TV and remotes) about something; `ok` is False for what went wrong."""
        self._spawn(self._send({"type": "toast", "text": text, "seconds": seconds}))
        self.note("*", text, ok=ok)

    # ---- requests and controls -------------------------------------------

    def _insert_fair(self, item):
        """Queue in rounds: everyone's first pick plays before anyone's second."""
        item["round"] = sum(1 for i in self.queue if i["requester"] == item["requester"])
        index = next((n for n, other in enumerate(self.queue) if other.get("round", 0) > item["round"]),
                     len(self.queue))
        self.queue.insert(index, item)
        return index + 1

    def add(self, track, requester, avatar=None):
        """Queue a track; returns (item, position in queue)."""
        if not isinstance(track, dict) or not music.VIDEO_ID.match(str(track.get("id") or "")):
            raise ValueError("That is not a track I can play.")
        if (track.get("duration") or 0) > config.MAX_TRACK_SECONDS:
            raise ValueError(f"“{track.get('title')}” runs {round(track['duration'] / 60)} minutes - "
                             f"the jukebox takes songs up to {config.MAX_TRACK_SECONDS // 60} minutes.")
        if self.current and self.current["id"] == track["id"]:
            raise ValueError("That one is playing right now.")
        if any(i["id"] == track["id"] for i in self.queue):
            raise ValueError("That one is already in the queue.")
        if len(self.queue) >= config.MAX_QUEUE:
            raise ValueError("The queue is full - try again after a few songs.")
        item = {k: track.get(k) for k in music.TRACK_FIELDS}
        item.update(title=str(item["title"] or "Unknown"), artist=str(item["artist"] or ""),
                    album=str(item["album"] or ""), thumb=str(item["thumb"] or ""),
                    duration=float(item["duration"] or 0), qid=uuid.uuid4().hex[:8],
                    requester=str(requester or "").strip()[:40] or "Someone",
                    avatar=avatar, source="request", note=None)
        position = self._insert_fair(item)
        self._spawn(self._prefetch(item))
        self._wake.set()
        self.changed()
        return item, position

    async def request_text(self, query, requester, avatar=None, title="", artist="", duration=0):
        """Queue the best match for free text or a YouTube link; `title` and `artist` name the
        song exactly when it was picked from suggestions, and then nothing else is accepted."""
        query, title, artist = (str(v or "").strip()[:200] for v in (query, title, artist))
        if not query:
            raise ValueError("Tell me which song.")
        try:
            duration = float(duration or 0)
        except (TypeError, ValueError):
            duration = 0
        found = await asyncio.to_thread(music.resolve, query, title, artist, duration)
        if not found:
            raise LookupError(f"Could not find “{title}” by {artist} on YouTube, so nothing was added. "
                              "Try a YouTube link." if title else f"Nothing found for “{query}”.")
        # The top match can be an hour-long mix of the song; take the first one of playable length.
        fits = [t for t in found if (t.get("duration") or 0) <= config.MAX_TRACK_SECONDS]
        return self.add((fits or found)[0], requester, avatar)

    def remove(self, qid):
        before = len(self.queue)
        self.queue = [i for i in self.queue if i["qid"] != qid]
        self.changed()
        return len(self.queue) != before

    async def skip(self, by=None):
        """End the current song with a short fade; `by` is who asked, announced to everyone."""
        if self.current is None:
            return
        if by:
            self.toast(f"Skipped by {by}", ok=True, seconds=5)
        if not self.paused:
            for step in (0.7, 0.45, 0.25, 0.1):
                await self.player.command("set_property", "volume", self.volume * step)
                await asyncio.sleep(0.12)
        await self.player.command("stop")

    async def restart(self):
        """Play the current song again from its beginning."""
        if self.current is None:
            return
        await self.player.command("seek", 0, "absolute")
        self._mark(0.0)
        self.changed()

    async def set_paused(self, paused, by=None):
        if self.current is None and self.loading is None and not self.queue:
            return
        self.paused_by = (by or None) if paused else None
        if self.current is not None:
            pos = await self.player.get("time-pos")
            await self.player.command("set_property", "pause", bool(paused))
            if pos is not None:
                self._mark(pos)
        self.paused = bool(paused)
        self.changed()

    async def set_volume(self, volume):
        try:
            volume = int(volume)
        except (TypeError, ValueError):
            raise ValueError("Volume must be a number from 0 to 100.") from None
        self.volume = max(0, min(config.MAX_VOLUME, volume))
        await self.player.command("set_property", "volume", self.volume)
        self.changed()

    def set_radio(self, enabled):
        self.radio_enabled = bool(enabled)
        if not self.radio_enabled:
            self.radio_next = self.radio_spare = None
        self._wake.set()
        self.changed()

    def set_vibe(self, vibe):
        if vibe not in VIBES:
            raise ValueError("The jukebox does not know that vibe - it may need an update.")
        if vibe == self.vibe:
            return
        self.vibe = vibe
        self.radio_next = self.radio_spare = None
        self._wake.set()
        self.changed()
        self._spawn(self._change_station())

    def trim_lyrics(self, delta):
        try:
            delta = float(delta)
        except (TypeError, ValueError):
            raise ValueError("The lyrics adjustment must be a number of seconds.") from None
        self.lyrics_trim = round(max(-MAX_LYRICS_TRIM, min(MAX_LYRICS_TRIM, self.lyrics_trim + delta)), 2)
        self.changed()

    async def command(self, command, requester, avatar=None):
        """Run one remote-control command (a dict with "cmd"); returns text for the sender or None.
        Raises ValueError/LookupError with a message meant for the sender."""
        kind = command.get("cmd")
        if kind == "request":
            # "id" asks for a song from the play history again; "q" is free text or a link,
            # with "title", "artist" and "duration" when it stands for one particular song.
            known = store.track(str(command.get("id"))) if command.get("id") else None
            if known:
                item, position = self.add(known, requester, avatar)
            else:
                item, position = await self.request_text(command.get("q"), requester, avatar,
                                                         command.get("title"), command.get("artist"),
                                                         command.get("duration"))
            where = "up next" if position == 1 else f"#{position} in the queue"
            held = " The jukebox is paused." if self.paused else ""
            return f"“{item['title']}” is {where}.{held}"
        if kind == "skip":
            await self.skip(by=requester or "someone who gave no name")
        elif kind == "restart":
            await self.restart()
        elif kind == "pause":
            await self.set_paused(bool(command.get("paused")), by=requester)
        elif kind == "volume":
            await self.set_volume(command.get("volume"))
        elif kind == "remove":
            self.remove(str(command.get("qid")))
        elif kind == "radio":
            self.set_radio(command.get("on"))
        elif kind == "vibe":
            self.set_vibe(str(command.get("id")))
        elif kind == "lyrics_trim":
            self.trim_lyrics(command.get("delta"))
        elif kind == "output":
            self._spawn(self.system.set_output(str(command.get("id"))))
        elif kind == "bt_scan":
            self._spawn(self.system.bt_scan())
        elif kind == "bt_connect":
            self._spawn(self.system.bt_connect(str(command.get("mac"))))
        elif kind in ("bt_disconnect", "bt_forget"):
            self._spawn(self.system.bt_disconnect(str(command.get("mac")), forget=kind == "bt_forget"))
        else:
            raise ValueError("The jukebox does not know that command - it may need an update.")
        return None

    # ---- radio -------------------------------------------------------------

    def _radio_allowed(self):
        start, _, end = config.RADIO_HOURS.partition("-")
        return self.radio_enabled and int(start) <= datetime.now().hour < int(end)

    async def _station(self, vibe):
        songs, at = self._stations.get(vibe, ((), float("-inf")))
        if time.monotonic() - at > STATION_REFRESH_S:
            try:
                songs = await asyncio.to_thread(music.station, VIBES[vibe][1])
                self._stations[vibe] = songs, time.monotonic()
            except Exception as exc:
                log.warning("station lookup for %s failed: %s", vibe, exc)
        return [t for t in songs if 0 < t["duration"] <= config.MAX_TRACK_SECONDS]

    @staticmethod
    def _stalest(tracks):
        """One of the tracks that have gone longest without being played."""
        last = store.last_played()
        ordered = sorted(tracks, key=lambda t: max(last.get(t["id"], 0), last.get(store.song_key(t), 0)))
        return random.choice(ordered[:max(1, len(ordered) // 4)])

    async def _similar(self, track, recent):
        try:
            found = await asyncio.to_thread(music.similar, track["id"])
        except Exception as exc:
            log.warning("radio lookup failed: %s", exc)
            return []
        return [t for t in found[:20] if not _heard(t, recent) and 0 < t["duration"] <= config.MAX_TRACK_SECONDS]

    async def _favourites(self):
        """The office playlist as (track, weight) pairs, looked up once a day."""
        found, at = self._favourite_tracks
        if time.monotonic() - at > STATION_REFRESH_S:
            try:
                tracks = await asyncio.to_thread(music.best_matches, [query for query, _ in FAVOURITES])
                found = [(t, weight) for t, (_, weight) in zip(tracks, FAVOURITES)
                         if t and 0 < t["duration"] <= config.MAX_TRACK_SECONDS]
                self._favourite_tracks = found, time.monotonic()
            except Exception as exc:
                log.warning("office playlist lookup failed: %s", exc)
        return found

    async def _pick_radio(self):
        """A track to play when nobody is asking, never one heard within the repeat gap while
        anything else is left. On a station: one of its songs. On "auto": a replay of, or
        something similar to, either what people requested (today's count most) or the office
        playlist."""
        vibe = self.vibe
        if not self._radio_allowed():
            return None
        if self._offline:
            # Without the internet, stay with songs that are already on disk.
            stored = [t for t in store.recent_plays(200) if music.cached(t["id"])
                      and not (self.current and self.current["id"] == t["id"])]
            return _radio_item(random.choice(stored), "Radio · offline, from the shelf", vibe) if stored else None
        recent = store.heard(config.RADIO_REPEAT_GAP_HOURS)
        for item in self.queue + [i for i in (self.current, self.radio_next, self.radio_spare) if i]:
            recent |= {item["id"], store.song_key(item)}
        if vibe != AUTO:
            songs = await self._station(vibe)
            fresh = [t for t in songs if not _heard(t, recent)]
            pick = random.choice(fresh) if fresh else self._stalest(songs) if songs else None
            return _radio_item(pick, f"Radio · {VIBES[vibe][0]}", vibe) if pick else None
        today = store.requested_today()
        asked = {t["id"] for t in today}
        requested = [(t, 3) for t in today] + [(t, 1) for t in store.requested_history() if t["id"] not in asked]
        favourites = await self._favourites()
        # Whichever side is drawn first, the other one steps in when it has nothing unheard left.
        sides = [requested, favourites]
        if random.random() >= config.RADIO_REQUEST_SHARE:
            sides.reverse()

        def draw(pairs):
            return random.choices([t for t, _ in pairs], [w for _, w in pairs])[0]

        def replay(track):
            return _radio_item(track, f"Radio · {VIBES[vibe][0]}", vibe)

        for seeds in filter(None, sides):
            fresh = [(t, w) for t, w in seeds if not _heard(t, recent)]
            if fresh and random.random() >= config.RADIO_DISCOVERY:
                return replay(draw(fresh))
            for _ in range(3):
                seed = draw(seeds)
                found = await self._similar(seed, recent)
                if found:
                    return _radio_item(random.choice(found), f"Radio · similar to “{seed['title']}”", vibe)
            if fresh:
                return replay(draw(fresh))
        everything = [t for t, _ in requested + favourites]
        return replay(self._stalest(everything)) if everything else None

    async def _prepare_radio(self):
        """Choose and download the next two radio tracks while the current one plays; with the
        second one ready, a skip starts at once too."""
        if self._preparing_radio:
            return
        self._preparing_radio = True
        try:
            for _ in range(4):
                slot = "radio_next" if self.radio_next is None else "radio_spare"
                if getattr(self, slot) is not None:
                    break
                item = await self._pick_radio()
                if item is None or item["vibe"] != self.vibe or not self._radio_allowed():
                    break
                setattr(self, slot, item)
                self.changed()
                await self._prefetch(item)
                if not music.cached(item["id"]) and getattr(self, slot) is item:
                    # It could not be fetched; another song takes its place.
                    setattr(self, slot, None)
        finally:
            self._preparing_radio = False

    async def _change_station(self):
        """Bring in the first song of a newly chosen vibe instead of waiting out the old one."""
        vibe = self.vibe
        for _ in range(240):
            ready = self.radio_next
            if self.vibe != vibe:
                return
            if ready is not None and ready["vibe"] == vibe and music.cached(ready["id"]):
                break
            if not self._preparing_radio:
                self._spawn(self._prepare_radio())
            await asyncio.sleep(0.5)
        playing, ready = self.current, self.radio_next
        if (playing is not None and playing["source"] == "radio"
                and playing.get("vibe") != vibe and not self.paused and not self.queue
                and ready is not None and music.cached(ready["id"])):
            await self.skip()

    # ---- playback ------------------------------------------------------------

    async def _prefetch(self, item, after=0):
        await asyncio.sleep(after)
        try:
            await music.download(item, elsewhere=item["source"] == "request")
        except Exception as exc:
            log.warning("prefetch of %s failed: %s", item["title"], exc)
        if "lyrics" not in item:
            item["lyrics"] = await lyrics.get(item)
            if item is self.current:
                self.changed()

    def _pop_request(self):
        """Take the first request that is not waiting for another try at its download."""
        now = time.monotonic()
        index = next((i for i, item in enumerate(self.queue)
                      if item.get("retry_at", 0) <= now or music.cached(item["id"])), None)
        if index is None:
            return None
        item = self.queue.pop(index)
        for other in self.queue:
            if other["requester"] == item["requester"]:
                other["round"] = max(0, other.get("round", 0) - 1)
        return item

    async def _take_next(self):
        item = self._pop_request() if self.queue else None
        if item is not None:
            return item
        if self._offline:
            self._offline = not await music.online()
        item, self.radio_next, self.radio_spare = self.radio_next, self.radio_spare, None
        if (item is not None and item["vibe"] == self.vibe
                and item["id"] not in store.recent_ids(1) and self._radio_allowed()
                and not self._offline):
            return item
        return await self._pick_radio()

    async def _play(self, item, start=0.0):
        """Play a track to its end; `start` picks up a song that was already playing."""
        if not music.cached(item["id"]):
            self.loading = item
            self.changed()
        try:
            path = await music.download(item, elsewhere=item["source"] == "request")
        except Exception as exc:
            self.loading = None
            log.warning("cannot fetch %s: %s", item["title"], exc)
            if item["source"] == "request" and item.get("tries", 0) < FETCH_RETRIES:
                # YouTube's refusals often pass; the request waits in the queue and gets another try.
                item["tries"] = item.get("tries", 0) + 1
                item["retry_at"] = time.monotonic() + FETCH_RETRY_S
                self.queue.append(item)
                self._spawn(self._prefetch(item, after=FETCH_RETRY_S))
                self.toast(f"Couldn't fetch “{item['title']}” - trying again in a couple of minutes")
            elif item["source"] == "request":
                self.toast(f"Couldn't fetch “{item['title']}” - skipping it")
            self._offline = not await music.online()
            await asyncio.sleep(3)
            return
        if "lyrics" not in item:
            item["lyrics"] = await lyrics.get(item)
        self.current, self.loading = item, None
        self._mark(start)
        if not start:
            store.add_play(item)
        self.changed()
        self._spawn(self._prepare_radio())
        log.info("playing %s - %s (%s)", item["artist"], item["title"], item["requester"] or item["note"])
        try:
            # A paused jukebox stays paused: the next song waits at its start.
            await self.player.command("set_property", "volume", self.volume)
            reason = await self.player.play(path, paused=self.paused, start=start)
        finally:
            self.current = None
            self._mark(0.0)
        if reason == "error":
            path.unlink(missing_ok=True)
            self.toast(f"Couldn't play “{item['title']}”")

    async def run(self):
        for item in self.queue:
            self._spawn(self._prefetch(item))
        while True:
            try:
                if not self.player.alive:
                    await self.player.start(self.volume)
                resumed, self._resume = self._resume, None
                if resumed is not None:
                    item, at = resumed
                    # Close to its end there is nothing left worth picking up.
                    if music.cached(item["id"]) and at < (item.get("duration") or 0) - RESUME_MARGIN:
                        await self._play(item, start=max(0.0, at - RESUME_REWIND))
                        continue
                    if item.get("source") == "request":
                        self.queue.insert(0, item)
                item = await self._take_next()
                if item is None:
                    self.paused = False
                    self.paused_by = None
                    self.changed()
                    self._wake.clear()
                    if not self.queue:
                        try:
                            await asyncio.wait_for(self._wake.wait(), 60)
                        except asyncio.TimeoutError:
                            pass
                    continue
                await self._play(item)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("playback loop error")
                await asyncio.sleep(5)

    async def keep_awake(self):
        """While paused, send the speaker a faint tone now and then so it does not switch itself off."""
        tone = config.DATA_DIR / "ping.wav"
        write_ping(tone, config.PING_LEVEL_DB)
        paused_for = 0
        while True:
            await asyncio.sleep(config.PING_SECONDS)
            paused_for = paused_for + config.PING_SECONDS if self.paused else 0
            if 0 < paused_for <= config.PING_HOURS * 3600:
                try:
                    await self.player.ping(tone)
                except (OSError, asyncio.TimeoutError):
                    log.warning("could not play the keep-awake tone")

    async def watch_net(self):
        """Keep the TV's network line current."""
        while True:
            try:
                self.net = await net.read()
                await self._send({"type": "net", **self.net})
            except OSError:
                log.warning("could not read the network state")
            await asyncio.sleep(config.NET_CHECK_SECONDS)

    async def ticker(self):
        """Keep the pages' clocks on the player's real position."""
        ticks = 0
        while True:
            await asyncio.sleep(1)
            ticks += 1
            try:
                if self.current is not None and self.player.alive:
                    pos = await self.player.get("time-pos")
                    if pos is not None and self.current is not None:
                        self._mark(pos)
                        if ticks % SAVE_POSITION_S == 0:
                            self._persist()
                        await self._send({"type": "tick", "pos": pos, "paused": self.paused})
            except ConnectionError:
                pass
