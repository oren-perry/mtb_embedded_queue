#!/bin/sh
# Run ON the Raspberry Pi, as the desktop user, from a git clone of the project:
#   git clone <repository> ~/office-jukebox && ~/office-jukebox/deploy/install.sh
# Needs a Pi OS / Ubuntu desktop image with auto-login, so the TV page can open at boot.
set -eu
cd "$(dirname "$0")/.."
[ "$PWD" = "$HOME/office-jukebox" ] || { echo "expected the project at ~/office-jukebox"; exit 1; }

# Waits for a running unattended upgrade instead of failing on its lock.
APT="sudo apt-get -o DPkg::Lock::Timeout=900"
$APT update || true
$APT install -y mpv ffmpeg curl unzip fonts-noto-core pulseaudio-module-bluetooth
# Any of these can show the TV page; install Chromium only when none is present.
command -v chromium >/dev/null || command -v chromium-browser >/dev/null || command -v firefox >/dev/null || \
    $APT install -y chromium || $APT install -y chromium-browser

# uv runs the app; deno is the JavaScript runtime yt-dlp needs for YouTube.
command -v uv >/dev/null || [ -x "$HOME/.local/bin/uv" ] || curl -LsSf https://astral.sh/uv/install.sh | sh
[ -x "$HOME/.deno/bin/deno" ] || curl -fsSL https://deno.land/install.sh | sh -s -- -y --no-modify-path
"$HOME/.local/bin/uv" sync

[ -f "$HOME/.config/office-jukebox.env" ] || cat > "$HOME/.config/office-jukebox.env" <<ENV
PATH=$HOME/.deno/bin:$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin
# Radio only during these hours; requests play at any time.
JUKEBOX_RADIO_HOURS=7-21
# JUKEBOX_GITHUB_REPO=oren-perry/mtb_embedded_queue
# JUKEBOX_GITHUB_TOKEN=github_pat_...
# JUKEBOX_SLACK_BOT_TOKEN=xoxb-...
# JUKEBOX_SLACK_APP_TOKEN=xapp-...
# JUKEBOX_SLACK_CHANNEL=C0123456789
ENV

mkdir -p "$HOME/.config/systemd/user"
cp deploy/*.service deploy/*.timer "$HOME/.config/systemd/user/"
# The service starts at boot, without waiting for the desktop login.
sudo loginctl enable-linger "$USER"
# The TV must never blank or lock.
if command -v gsettings >/dev/null; then
    gsettings set org.gnome.desktop.session idle-delay 0 || true
    gsettings set org.gnome.desktop.screensaver lock-enabled false || true
    gsettings set org.gnome.settings-daemon.plugins.power sleep-inactive-ac-type nothing || true
    gsettings set org.gnome.desktop.notifications show-banners false || true
fi
systemctl --user daemon-reload
systemctl --user enable --now jukebox.service jukebox-update.timer
systemctl --user enable jukebox-kiosk.service
echo "Done. Requests: http://$(hostname -I | cut -d' ' -f1):8080   (the TV page opens at next login)"
