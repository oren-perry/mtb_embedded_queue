# Office Jukebox

A Raspberry Pi on the office TV plays what people ask for. Anyone opens the remote page, picks a
song, and the TV shows it with its lyrics (time-synced when a timed version exists), the queue
and who asked for what. When nobody is asking it plays radio built from the day's requests.

- **Music**: YouTube Music search (`ytmusicapi`), audio fetched with `yt-dlp`, played by `mpv`.
  No account or API key.
- **Lyrics**: [LRCLIB](https://lrclib.net), free and keyless.
- **Pages**: `/tv` is the TV display and `/` a simple request page, both served by the Pi;
  `docs/index.html` is the remote page, hosted on GitHub Pages for everyone who cannot reach the
  Pi directly.

## Behaviour

- **Queue**: fair by rounds: everyone's first pick plays before anyone's second. A request plays
  when the current song ends, whether that one was a request or the radio. Duplicates, songs over
  the length limit (15 minutes, which keeps hour-long mixes out; a typed request takes the first
  match that fits) and a full queue are refused with a message to the sender.
- **Pause** is sticky: a paused jukebox stays paused through skips and new requests, the next
  song waits at its start, and the sender of a request is told it is paused. While paused, a
  faint low tone goes out every 30 seconds so a speaker that switches itself off in silence
  stays on; after 1.5 hours of pause that stops (`JUKEBOX_PING_SECONDS`, `JUKEBOX_PING_HOURS`,
  `JUKEBOX_PING_LEVEL_DB`).
- **Radio**: plays when the queue is empty, in the vibe chosen on the remote page. "Our picks"
  plays songs similar to today's requests, replays requests of earlier days, and
  does the same with the office playlist (`FAVOURITES` in `jukebox/core.py`, where songs shared
  by more people come up more often); the
  other vibes (Chill, Lo-fi, Rock, Rap, ...) are stations of songs YouTube Music finds for that style.
  Choosing a vibe fades the current radio song out as soon as the first song of the new one is
  ready. It does not play a song that was heard in the last 24 hours (`JUKEBOX_RADIO_REPEAT_GAP_HOURS`;
  when a vibe runs out of unheard songs it takes the ones heard longest ago), only plays inside `JUKEBOX_RADIO_HOURS`,
  and can be switched off from the remote page.
- **No waiting**: a request is downloaded the moment it is queued, and the radio keeps its next
  two songs downloaded, so the next song and a skip both start at once. A song that cannot be
  downloaded ahead of time is replaced by another.
- **Restarts**: queue, interrupted song, volume and settings are kept on disk.
- **No internet**: radio falls back to songs already on disk and goes back online by itself.
- **YouTube changes**: the jukebox installs the newest `yt-dlp` once a day, and again when
  downloads start failing while the internet is up; every update also brings `yt-dlp` and
  `ytmusicapi` to their newest.
- **YouTube's bot check**: a download YouTube refuses ("confirm you're not a bot") is asked for
  again as its music and embedded players, which hand it over.
- **A request that will not download**: the jukebox looks for another YouTube upload of the same
  song (same title and artist words, within 8 seconds of its length, no cover or live version),
  then for one on SoundCloud (within 3 seconds, since most of what is there are covers). When
  none works the request goes to the end of the queue and is tried again twice, two minutes
  apart, while other songs play. The latest failures and what replaced them are in the published state
  (`problems`).
- **Sound output and Bluetooth**: chosen from the remote page's Settings; the choice and the
  paired speaker are remembered and restored when they reappear. Lyrics shift by 0.2 s on a
  Bluetooth speaker, and can be nudged from Settings.

## Run

    uv run python -m jukebox        # needs mpv, ffmpeg and deno on PATH

Then open `http://<host>:8080/` to request and `http://<host>:8080/tv` for the display.

## Settings

Environment variables, see `jukebox/config.py`. The useful ones:

| Variable | Default | |
|---|---|---|
| `JUKEBOX_PORT` | 8080 | |
| `JUKEBOX_PUBLIC_URL` | LAN address | address (and QR code) the TV shows for requests |
| `JUKEBOX_RADIO_HOURS` | `0-24` | radio only inside these hours, e.g. `7-21`; requests always play |
| `JUKEBOX_RADIO_DISCOVERY` | 0.5 | share of radio picks that are new similar songs |
| `JUKEBOX_LYRICS_OFFSET_MS` | 300 | base lyrics lead; fine tuning is in the remote page's Settings |
| `JUKEBOX_MAX_VOLUME` | 100 | remote controls cannot go louder |
| `JUKEBOX_MAX_TRACK_SECONDS` | 900 | longest song accepted |
| `JUKEBOX_MPV_ARGS` | | extra mpv flags |
| `JUKEBOX_GITHUB_REPO`, `JUKEBOX_GITHUB_TOKEN` | | enables the remote page link |
| `JUKEBOX_SLACK_BOT_TOKEN`, `JUKEBOX_SLACK_APP_TOKEN`, `JUKEBOX_SLACK_CHANNEL` | | enables the Slack bot |

## Remote page (GitHub)

The office networks do not let browsers reach the Pi, so the remote page never talks to it.
Both sides only talk to GitHub, through two issues of a repository:

- **Jukebox state**: the Pi keeps the issue body equal to its state (now playing, queue,
  history, outputs, Bluetooth devices).
- **Jukebox commands**: the page adds one comment per action (`{"cmd": "request", "q": "..."}`,
  `skip`, `restart`, `pause`, `volume`, `remove`, `radio`, `vibe`, `lyrics_trim`, `output`, `bt_scan`, `bt_connect`,
  `bt_disconnect`, `bt_forget`); the Pi polls, runs it and deletes the comment. Only comments by
  the repository's owner, members or collaborators are accepted, and a per-minute cap applies.

An action reaches the Pi in about 2 seconds; the page shows the wanted value (volume, pause,
a requested song) at once and confirms it when the Pi answers. Song suggestions on the page come from the Deezer
catalogue (callable from a browser); the Pi then finds that song on YouTube Music, or among
plain YouTube videos when the catalogue lacks it, taking the one whose length is closest to
the suggestion's and passing over karaoke, cover, live and slowed renditions that were not
asked for; it refuses the request rather than queue a different song. Up to three songs
people asked for before lead the list when every typed word starts a word of their title or artist. Typing anywhere on the page
goes to the search box, and adding a song empties it. "Load more" fetches the next batch of
suggestions, and the Albums switch searches albums instead: opening one lists its songs, each
with its own Add.

The project is published to a public repository with `deploy/publish.sh`: one snapshot commit
without the local history, pushed with a deploy key (`~/.ssh/jukebox_page`). Every push there
publishes the page in `docs/`. With the
repository secret `JUKEBOX_PAGE_TOKEN` set (a fine-grained token limited to that repository's
issues), the workflow bakes it into the published page and nobody signs in; people type a name
once. Without the secret, each visitor pastes a token of their own. Either way the page asks for
the office password every time it opens, answering wrong guesses with a hundred steadily darker replies, (`PASSWORD` in `docs/index.html`); it is readable in the
page's source, so it keeps passers-by out and nothing more.

On the Pi, `~/.config/office-jukebox.env` holds `JUKEBOX_GITHUB_REPO=owner/repo` and
`JUKEBOX_GITHUB_TOKEN` (the same issues-only token).

## Raspberry Pi

Clone the published repository to `~/office-jukebox` on the Pi and run `deploy/install.sh` there. It installs
the dependencies, a systemd user service that starts at boot, and a full-screen browser on
`/tv` at login (`jukebox-kiosk.service` running `deploy/kiosk.sh`, restarted if it exits), and
turns off screen blanking. A 4K screen keeps its own mode and the picture is drawn at 1080p
and stretched: switching the HDMI signal of this Pi to 1080p took its Wi-Fi down once and
froze it another time.

Updates need no access to the Pi: every 5 minutes `deploy/update.sh` fetches the published
snapshot (`deploy/publish.sh`), and when
it moved, checks it out, syncs dependencies and restarts the jukebox only when its program changed (not for the remote page or the deploy
scripts). A restart, whether an update or a power cut, pauses the music for a few seconds and
the song carries on where it was. If the new commit does not
answer within a minute the previous one is put back and that commit is not tried again. The
running commit shows at the bottom of the remote page's Settings. The repository is public, so
the Pi needs no key to read it (`JUKEBOX_UPDATE_URL` points it elsewhere).

The Pi's own pages have no login: anyone on its network can queue, skip and change volume.

## Slack

Optional and unused so far: create the app from `deploy/slack-manifest.yaml` and set the three
variables. Every top-level message in the channel is a request; `queue`, `skip`, `pause`,
`resume` are commands.
