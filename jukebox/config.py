"""Settings, all overridable with JUKEBOX_* environment variables."""
import os
import subprocess
from pathlib import Path


def _env(name, default):
    return type(default)(os.environ.get("JUKEBOX_" + name, default))


PORT = _env("PORT", 8080)
PROJECT_DIR = Path(__file__).resolve().parent.parent


def _version():
    """Short hash of the checked-out commit, or "" when the project is not a git checkout."""
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=PROJECT_DIR, capture_output=True,
                              text=True, timeout=5, check=True).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


VERSION = _version()
DATA_DIR = Path(_env("DATA_DIR", str(Path.home() / ".local/share/office-jukebox")))
CACHE_DIR = DATA_DIR / "cache"
CACHE_MAX_GB = _env("CACHE_MAX_GB", 4.0)
# Kept short: unix socket paths are limited to about 100 characters.
MPV_SOCKET = _env("MPV_SOCKET", f"/tmp/office-jukebox-{os.getuid()}.sock")

# Address shown on the TV for people to open; empty = detect the LAN address.
PUBLIC_URL = _env("PUBLIC_URL", "")

# Extra mpv arguments, e.g. "--audio-device=alsa/hdmi:CARD=vc4hdmi0,DEV=0".
MPV_ARGS = _env("MPV_ARGS", "").split()
START_VOLUME = _env("START_VOLUME", 70)
# Remote controls cannot go louder than this.
MAX_VOLUME = _env("MAX_VOLUME", 100)

# While paused, a faint low tone goes to the speaker this often, so a speaker that switches itself
# off after a while of silence stays on; after this many hours of pause it is left to switch off.
PING_SECONDS = _env("PING_SECONDS", 30)
PING_HOURS = _env("PING_HOURS", 1.5)
# Loudness of that tone relative to full scale; raise it if the speaker still switches off.
PING_LEVEL_DB = _env("PING_LEVEL_DB", -60.0)
NET_PING_HOST = _env("NET_PING_HOST", "8.8.8.8")
NET_CHECK_SECONDS = _env("NET_CHECK_SECONDS", 10)

MAX_TRACK_SECONDS = _env("MAX_TRACK_SECONDS", 900)
MAX_QUEUE = _env("MAX_QUEUE", 50)

# Positive shows lyric lines earlier, negative later (TVs often delay audio).
LYRICS_OFFSET_MS = _env("LYRICS_OFFSET_MS", 300)

# Radio plays when the queue is empty, only inside these local hours ("8-20").
RADIO_HOURS = _env("RADIO_HOURS", "0-24")
# Share of radio picks that are new songs similar to requests (rest are replays).
RADIO_DISCOVERY = _env("RADIO_DISCOVERY", 0.5)
# On "Our picks", share of radio picks that follow people's requests (rest: the office favourites).
RADIO_REQUEST_SHARE = _env("RADIO_REQUEST_SHARE", 0.6)
# The radio does not play a song that was heard within this many hours.
RADIO_REPEAT_GAP_HOURS = _env("RADIO_REPEAT_GAP_HOURS", 24.0)
# Requests from this many days back seed the radio when nobody requested today.
RADIO_HISTORY_DAYS = _env("RADIO_HISTORY_DAYS", 14)

SLACK_BOT_TOKEN = _env("SLACK_BOT_TOKEN", "")
SLACK_APP_TOKEN = _env("SLACK_APP_TOKEN", "")
# Channel ID to listen in; empty = every channel the bot is a member of.
SLACK_CHANNEL = _env("SLACK_CHANNEL", "")

# Remote control through a GitHub repo's issues ("owner/name"); see jukebox/github.py.
GITHUB_REPO = _env("GITHUB_REPO", "")
GITHUB_TOKEN = _env("GITHUB_TOKEN", "")
GITHUB_POLL_SECONDS = _env("GITHUB_POLL_SECONDS", 1.0)
# More remote commands than this in a minute are dropped (the page may be public).
GITHUB_COMMANDS_PER_MINUTE = _env("GITHUB_COMMANDS_PER_MINUTE", 30)

DATA_DIR.mkdir(parents=True, exist_ok=True)
CACHE_DIR.mkdir(parents=True, exist_ok=True)
