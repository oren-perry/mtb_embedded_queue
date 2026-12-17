"""Optional Slack front: every message in the jukebox channel is a song request.

Uses Socket Mode, so the Pi needs no inbound connection from the internet.
"""
import logging
import re

from . import config

log = logging.getLogger(__name__)
_LINK = re.compile(r"<(https?://[^|>]+)(?:\|[^>]*)?>")
HELP = ("Post a song name (or a YouTube link) and I'll queue it. "
        "Also: `queue`, `skip`, `pause`, `resume`.")


def _describe(item):
    by = item["requester"] or item["note"]
    return f"*{item['title']}* - {item['artist']} _({by})_"


async def run(jukebox):
    from slack_bolt.adapter.socket_mode.async_handler import AsyncSocketModeHandler
    from slack_bolt.async_app import AsyncApp

    app = AsyncApp(token=config.SLACK_BOT_TOKEN)
    names = {}

    async def name_of(user):
        if user not in names:
            profile = (await app.client.users_info(user=user))["user"]["profile"]
            names[user] = profile.get("display_name") or profile.get("real_name") or "Someone"
        return names[user]

    async def answer(text):
        command = text.lower()
        if command in ("help", "?"):
            return HELP
        if command in ("skip", "next"):
            await jukebox.skip()
            return "Skipped."
        if command in ("pause", "resume", "play"):
            await jukebox.set_paused(command == "pause")
            return "Paused." if command == "pause" else "Playing."
        if command in ("queue", "np", "now playing"):
            lines = [f"Now: {_describe(jukebox.current)}" if jukebox.current else "Nothing is playing."]
            lines += [f"{n}. {_describe(i)}" for n, i in enumerate(jukebox.queue, 1)]
            return "\n".join(lines)
        return None

    @app.event("message")
    async def on_message(event, say):
        # Thread replies are people talking about a song, not asking for one.
        if event.get("subtype") or event.get("bot_id") or event.get("thread_ts"):
            return
        if config.SLACK_CHANNEL and event.get("channel") != config.SLACK_CHANNEL:
            return
        text = _LINK.sub(r"\1", event.get("text") or "").strip()
        if not text:
            return
        try:
            reply = await answer(text)
            if reply is None:
                item, position = await jukebox.request_text(text, await name_of(event["user"]))
                where = "up next" if position == 1 else f"#{position} in the queue"
                reply = f"Queued *{item['title']}* - {item['artist']} ({where})"
        except (ValueError, LookupError) as exc:
            reply = str(exc)
        except Exception:
            log.exception("slack request failed")
            reply = "Something went wrong finding that one."
        await say(text=reply, thread_ts=event["ts"])

    try:
        await AsyncSocketModeHandler(app, config.SLACK_APP_TOKEN).start_async()
    except Exception:
        log.exception("slack bot stopped")
