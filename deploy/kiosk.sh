#!/bin/sh
# Shows the TV page full-screen and brings the browser back if it ever exits.
# Runs as jukebox-kiosk.service, inside the desktop session.
url=http://localhost:8080/tv
until curl -sf http://localhost:8080/api/state >/dev/null; do sleep 1; done
# A snap browser lives outside this service, so one left over from an earlier run is closed here.
pkill -u "$(id -u)" -f '[-]-kiosk' && sleep 2

# GNOME opens its window overview at login and whenever the pointer hits a corner, which shrinks
# the TV page and shows the dock; keep closing it. A screen that was plugged in or changed mode
# after the browser started leaves the page at the old size, so the browser is restarted then.
gsettings set org.gnome.desktop.interface enable-hot-corners false 2>/dev/null || true
screen() { xrandr --current 2>/dev/null | grep -F '*' | tr -s ' '; }

# A Pi cannot draw this page smoothly at 4K, so a larger screen is drawn at 1080p and stretched
# by the display hardware. The screen itself stays in the mode it chose: on this Pi, switching
# the HDMI signal to 1080p knocked out the Wi-Fi within seconds once and froze the Pi another time.
fit_screen() {
    set -- $(xrandr --current 2>/dev/null | awk '
        / connected/ { out = $1; for (i = 2; i <= NF; i++) if ($i ~ /^[0-9]+x[0-9]+\+/) { split($i, shown, "x") } }
        /\*/ && out { split($1, mode, "x"); print out, mode[1], mode[2], shown[1]; exit }')
    [ $# = 4 ] || return 0
    if [ "$2" -gt 1920 ] && [ "$4" != 1920 ]; then
        xrandr --output "$1" --scale-from "1920x$(( $3 * 1920 / $2 ))" 2>/dev/null || true
    fi
}

fit_screen
(
    seen=$(screen)
    while sleep 5; do
        gdbus call --session --dest org.gnome.Shell --object-path /org/gnome/Shell \
            --method org.freedesktop.DBus.Properties.Set org.gnome.Shell OverviewActive '<false>' >/dev/null 2>&1
        fit_screen
        now=$(screen)
        if [ "$now" != "$seen" ]; then
            seen=$now
            pkill -u "$(id -u)" -f '[-]-kiosk' || true
        fi
    done
) &

if browser=$(command -v chromium || command -v chromium-browser); then
    while true; do
        "$browser" --kiosk --noerrdialogs --disable-infobars --disable-session-crashed-bubble --no-first-run "$url"
        sleep 2
    done
fi

# Firefox: a profile of its own, so no welcome page, crash-restore prompt or update nag can
# cover the TV. The snap build can only use folders under ~/snap/firefox/common.
if [ -d "$HOME/snap/firefox/common" ]; then
    profile=$HOME/snap/firefox/common/jukebox-kiosk
else
    profile=$HOME/.local/share/office-jukebox/kiosk-profile
fi
mkdir -p "$profile"
cat > "$profile/user.js" <<'PREFS'
user_pref("browser.sessionstore.resume_from_crash", false);
user_pref("browser.sessionstore.max_resumed_crashes", 0);
user_pref("browser.shell.checkDefaultBrowser", false);
user_pref("browser.aboutwelcome.enabled", false);
user_pref("browser.startup.homepage_override.mstone", "ignore");
user_pref("startup.homepage_welcome_url", "");
user_pref("startup.homepage_welcome_url.additional", "");
user_pref("datareporting.policy.dataSubmissionEnabled", false);
user_pref("toolkit.telemetry.reportingpolicy.firstRun", false);
user_pref("browser.tabs.warnOnClose", false);
user_pref("full-screen-api.warning.timeout", 0);
user_pref("app.update.auto", false);
PREFS
while true; do
    firefox --kiosk --no-remote --profile "$profile" "$url"
    sleep 2
done
