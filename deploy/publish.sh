#!/bin/sh
# Publishes the project to its public GitHub repository as one snapshot commit, without the
# local history. That repository is where the Pi fetches its updates from, and its Pages
# workflow publishes the remote page (docs/) on every push.
#   deploy/publish.sh [owner/repo] [private-key-file]
# The push uses a deploy key of that repository (with write access).
set -eu
repo=${1:-oren-perry/mtb_embedded_queue}
key=${2:-$HOME/.ssh/jukebox_page}
src=$(cd "$(dirname "$0")/.." && pwd)
[ -z "$(git -C "$src" status --porcelain)" ] || { echo "commit your changes first: the snapshot is taken from HEAD"; exit 1; }
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

git -C "$src" archive HEAD | tar -x -C "$work"
owner=${repo%%/*}
cd "$work"
git init -q -b main
git add -A
git -c user.name="$owner" -c user.email="$owner@users.noreply.github.com" -c commit.gpgsign=false \
    commit -q -m "Office jukebox, snapshot of $(git -C "$src" rev-parse --short HEAD)"
# No ssh config and no agent: only the deploy key may be offered.
GIT_SSH_COMMAND="ssh -F /dev/null -i $key -o IdentitiesOnly=yes -o IdentityAgent=none" git push -q --force "git@github.com:$repo.git" main
echo "published $(git rev-parse --short HEAD) to $repo"
