"""Play history and lyrics cache (sqlite)."""
import json
import sqlite3
import time
from datetime import datetime

from . import config

_db = sqlite3.connect(config.DATA_DIR / "jukebox.db")
_db.row_factory = sqlite3.Row
_db.executescript(
    """
    CREATE TABLE IF NOT EXISTS plays (
        video_id TEXT, title TEXT, artist TEXT, album TEXT, duration REAL,
        thumb TEXT, requester TEXT, source TEXT, played_at REAL);
    CREATE INDEX IF NOT EXISTS plays_at ON plays (played_at);
    CREATE TABLE IF NOT EXISTS lyrics (
        video_id TEXT PRIMARY KEY, data TEXT, fetched_at REAL);
    """
)


def add_play(item):
    _db.execute(
        "INSERT INTO plays VALUES (?,?,?,?,?,?,?,?,?)",
        (item["id"], item["title"], item["artist"], item["album"], item["duration"],
         item["thumb"], item["requester"], item["source"], time.time()),
    )
    _db.commit()


def recent_ids(hours):
    rows = _db.execute("SELECT DISTINCT video_id FROM plays WHERE played_at >= ?",
                       (time.time() - hours * 3600,))
    return {r[0] for r in rows}


def song_key(track):
    """Names the song whatever upload it comes from, so two videos of one song count as one."""
    return f"{track['title']}\n{track['artist']}".casefold()


def heard(hours):
    """Ids and song keys of everything played in the last `hours`."""
    rows = _db.execute("SELECT DISTINCT video_id, title, artist FROM plays WHERE played_at >= ?",
                       (time.time() - hours * 3600,)).fetchall()
    return {r["video_id"] for r in rows} | {song_key(r) for r in rows}


def last_played():
    """When each song was last played, by id and by song key."""
    rows = _db.execute("SELECT video_id, title, artist, MAX(played_at) AS at FROM plays GROUP BY video_id")
    found = {}
    for r in rows:
        for key in (r["video_id"], song_key(r)):
            found[key] = max(found.get(key, 0), r["at"])
    return found


def _requested_since(ts):
    rows = _db.execute(
        """SELECT video_id AS id, title, artist, album, duration, thumb, requester,
                  MAX(played_at) FROM plays
           WHERE source = 'request' AND played_at >= ? GROUP BY video_id""", (ts,))
    return [{k: r[k] for k in ("id", "title", "artist", "album", "duration", "thumb", "requester")}
            for r in rows]


def recent_plays(limit):
    """The latest plays, newest first, each song once."""
    rows = _db.execute(
        """SELECT video_id AS id, title, artist, album, duration, thumb, requester, source,
                  MAX(played_at) AS played_at FROM plays
           GROUP BY video_id ORDER BY played_at DESC LIMIT ?""", (limit,))
    return [dict(r) for r in rows]


def most_requested(limit):
    """The songs people asked for most often, most asked first. Radio plays do not count."""
    rows = _db.execute(
        """SELECT video_id AS id, title, artist, duration FROM plays WHERE source = 'request'
           GROUP BY video_id ORDER BY COUNT(*) DESC, MAX(played_at) DESC LIMIT ?""", (limit,))
    return [dict(r) for r in rows]


def track(video_id):
    """A song that has played before, by its id."""
    row = _db.execute(
        """SELECT video_id AS id, title, artist, album, duration, thumb FROM plays
           WHERE video_id = ? ORDER BY played_at DESC LIMIT 1""", (video_id,)).fetchone()
    return dict(row) if row else None


def requested_today():
    midnight = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    return _requested_since(midnight.timestamp())


def requested_history():
    return _requested_since(time.time() - config.RADIO_HISTORY_DAYS * 86400)


def get_lyrics(video_id, max_age):
    row = _db.execute("SELECT data, fetched_at FROM lyrics WHERE video_id = ?", (video_id,)).fetchone()
    if row and time.time() - row["fetched_at"] < max_age:
        return json.loads(row["data"])
    return None


def put_lyrics(video_id, data):
    _db.execute("INSERT OR REPLACE INTO lyrics VALUES (?,?,?)", (video_id, json.dumps(data), time.time()))
    _db.commit()
