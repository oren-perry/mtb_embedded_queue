#!/bin/sh
# Run by jukebox-update.timer on the Pi: brings the checkout to the newest published commit and
# restarts the jukebox when its program changed. A commit that does not come up is given up on and the previous one is
# put back, so a bad update cannot leave a Pi that nobody can reach without its music.
set -u

# Everything runs from this function, so replacing this file mid-update cannot derail it.
main() {
    cd "$(dirname "$0")/.." || exit 1
    # One update at a time: a second run would judge the first one's restart as a failure.
    exec 9> .git/jukebox-update.lock
    flock -n 9 || exit 0
    # The public repository the project is published to (deploy/publish.sh); reading it needs no key.
    url=${JUKEBOX_UPDATE_URL:-https://github.com/oren-perry/mtb_embedded_queue.git}
    # A fetch that hangs on a dropped connection would hold up every later check.
    timeout 120 git fetch -q "$url" main || exit 0
    old=$(git rev-parse HEAD)
    new=$(git rev-parse FETCH_HEAD)
    [ "$old" != "$new" ] || exit 0
    [ "$(cat .git/jukebox-rejected 2>/dev/null)" != "$new" ] || exit 0

    echo "updating $old -> $new"
    if apply "$new" && healthy; then
        echo "running $new"
    else
        echo "$new does not run, going back to $old"
        echo "$new" > .git/jukebox-rejected
        apply "$old"
    fi
}

apply() {
    before=$(git rev-parse HEAD)
    git reset -q --hard "$1" || return 1
    uv sync -q || return 1
    # The libraries that talk to YouTube go stale fast; they run at their newest, not at the
    # versions the project was published with.
    uv sync -q --upgrade-package yt-dlp --upgrade-package ytmusicapi || true
    cp deploy/*.service deploy/*.timer "$HOME/.config/systemd/user/"
    systemctl --user daemon-reload
    # Only what the running program is made of needs a restart; the remote page and the
    # deploy scripts do not, and the music plays on.
    if ! git diff --quiet "$before" "$1" -- jukebox web pyproject.toml uv.lock deploy/jukebox.service; then
        systemctl --user restart jukebox
    fi
    # The TV page reloads by itself; the browser only restarts when its own launcher changed.
    if ! git diff --quiet "$before" "$1" -- deploy/kiosk.sh deploy/jukebox-kiosk.service; then
        systemctl --user try-restart jukebox-kiosk
    fi
}

# Up means: the service answers, and still does a little later (not a crash loop).
healthy() {
    url="http://localhost:${JUKEBOX_PORT:-8080}/api/state"
    for _ in 1 2 3 4 5 6 7 8 9 10 11 12; do
        sleep 5
        if curl -fs -o /dev/null "$url"; then
            sleep 20
            curl -fs -o /dev/null "$url"
            return
        fi
    done
    return 1
}

main
