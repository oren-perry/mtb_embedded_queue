"""Remote control through a GitHub repository, for offices where browsers cannot reach the Pi.

Two issues in the repo are the whole link, and the Pi only ever makes outbound HTTPS calls:

  "Jukebox state"     its body is the jukebox state as JSON; the Pi rewrites it on every change.
  "Jukebox commands"  each comment is one JSON command from the remote page (docs/index.html),
                      signed by GitHub with its author; the Pi runs it and deletes the comment.
"""
import asyncio
import json
import logging
import time
from datetime import datetime

import aiohttp

from . import config

log = logging.getLogger(__name__)
API = "https://api.github.com"
STATE_TITLE = "Jukebox state"
COMMANDS_TITLE = "Jukebox commands"
COMMANDS_BODY = "Comments here are commands sent by the jukebox page. The jukebox removes each one once it has run."
TRUSTED = ("OWNER", "MEMBER", "COLLABORATOR")
# Unsent state is refreshed this often so the page can tell the jukebox is alive.
HEARTBEAT_SECONDS = 60
# A command this old was sent while the jukebox was down; running it now would only surprise.
MAX_REQUEST_AGE = 3600
MAX_CONTROL_AGE = 60
# Changes come in bursts (queue, then prefetch, then lyrics) and are sent as one edit after
# this long; the answer to a command somebody is waiting for goes out sooner.
COMMAND_TIMEOUT = 90
PUBLISH_DELAY = 1.0
ANSWER_DELAY = 0.15


class Link:
    def __init__(self, jukebox, http):
        self.jb = jukebox
        self.http = http
        self.repo = f"{API}/repos/{config.GITHUB_REPO}"
        self.dirty = asyncio.Event()
        # Set once a command has run: its outcome should not wait out the burst delay.
        self.answered = asyncio.Event()
        self.names = {}
        self.handled = set()
        self.recent = []

    async def call(self, method, url, **kwargs):
        """One API call; returns (status, parsed body or None, headers)."""
        async with self.http.request(method, url, **kwargs) as resp:
            if resp.status in (403, 429) and resp.headers.get("X-RateLimit-Remaining") == "0":
                wait = max(30, int(resp.headers.get("X-RateLimit-Reset", "0")) - time.time())
                log.warning("GitHub rate limit reached, waiting %ds", wait)
                await asyncio.sleep(wait)
            if resp.status >= 400:
                raise RuntimeError(f"GitHub {method} {url.removeprefix(API)}: {resp.status} {(await resp.text())[:200]}")
            body = await resp.json() if resp.status not in (204, 304) else None
            return resp.status, body, resp.headers

    async def find_issues(self):
        _, issues, _ = await self.call("GET", self.repo + "/issues", params={"state": "open", "per_page": "100"})
        numbers = {i["title"]: i["number"] for i in reversed(issues) if "pull_request" not in i}
        for title, body in ((STATE_TITLE, "{}"), (COMMANDS_TITLE, COMMANDS_BODY)):
            if title not in numbers:
                _, issue, _ = await self.call("POST", self.repo + "/issues", json={"title": title, "body": body})
                numbers[title] = issue["number"]
        return numbers[STATE_TITLE], numbers[COMMANDS_TITLE]

    # ---- state out -----------------------------------------------------------

    def state_body(self):
        state = self.jb.snapshot()
        if state["current"]:
            del state["current"]["lyrics"]
        del state["url"], state["lyrics_offset"]
        state["history"] = [{k: t[k] for k in ("id", "title", "artist", "thumb", "duration")} for t in state["history"]]
        state.update(at=time.time(), events=list(self.jb.events))
        return "```json\n" + json.dumps(state, ensure_ascii=False, indent=1) + "\n```"

    async def publish(self, number):
        while True:
            try:
                await asyncio.wait_for(self.dirty.wait(), HEARTBEAT_SECONDS)
            except asyncio.TimeoutError:
                pass
            try:
                await asyncio.wait_for(self.answered.wait(), PUBLISH_DELAY)
                await asyncio.sleep(ANSWER_DELAY)
            except asyncio.TimeoutError:
                pass
            self.answered.clear()
            self.dirty.clear()
            try:
                await self.call("PATCH", f"{self.repo}/issues/{number}", json={"body": self.state_body()})
            except Exception as exc:
                # Whatever one round runs into, the next one is tried: without this link nobody
                # can reach the jukebox.
                log.warning("could not publish state: %r", exc)
                await asyncio.sleep(10)
                self.dirty.set()

    # ---- commands in -----------------------------------------------------------

    async def name_of(self, login):
        if login not in self.names:
            try:
                _, user, _ = await self.call("GET", f"{API}/users/{login}")
                self.names[login] = user.get("name") or login
            except (RuntimeError, aiohttp.ClientError, asyncio.TimeoutError):
                return login
        return self.names[login]

    async def run_command(self, login, avatar, command, age):
        jb, kind = self.jb, command.get("cmd")
        if age > (MAX_REQUEST_AGE if kind == "request" else MAX_CONTROL_AGE):
            return
        now = time.monotonic()
        self.recent = [t for t in self.recent if now - t < 60] + [now]
        if len(self.recent) > config.GITHUB_COMMANDS_PER_MINUTE:
            return
        # The page may share one token between all visitors; then the command says who is asking
        # ("name") and which browser gets the answer ("from").
        sender = str(command.get("from") or login)[:40]
        name = str(command.get("name") or "").strip()[:40]
        try:
            text = await jb.command(command, name or await self.name_of(login), None if name else avatar)
        except (ValueError, LookupError) as exc:
            jb.note(sender, str(exc), ok=False)
        except ConnectionError:
            raise
        except Exception:
            log.exception("remote command failed")
            jb.note(sender, "Something went wrong with that one.", ok=False)
        else:
            if text:
                jb.note(sender, text)

    async def handle(self, comment):
        login = comment["user"]["login"]
        try:
            command = json.loads(comment["body"])
            if not isinstance(command, dict) or comment.get("author_association") not in TRUSTED:
                raise ValueError("not a command from a member")
            created = datetime.fromisoformat(comment["created_at"].replace("Z", "+00:00")).timestamp()
            await self.run_command(login, comment["user"].get("avatar_url"), command, time.time() - created)
        except (ValueError, TypeError) as exc:
            log.info("ignored comment from %s: %s", login, exc)
        except ConnectionError as exc:
            log.warning("command from %s failed: %s", login, exc)

    async def poll(self, number):
        url, etag = f"{self.repo}/issues/{number}/comments", None
        while True:
            await asyncio.sleep(config.GITHUB_POLL_SECONDS)
            try:
                # An unchanged list answers 304, which does not count against the rate limit.
                status, comments, headers = await self.call(
                    "GET", url, params={"per_page": "100"}, headers={"If-None-Match": etag} if etag else {})
                if status == 304:
                    continue
                etag = headers.get("ETag")
                for comment in comments:
                    if comment["id"] not in self.handled:
                        self.handled.add(comment["id"])
                        try:
                            # A command that never finishes must not hold up the ones after it.
                            await asyncio.wait_for(self.handle(comment), COMMAND_TIMEOUT)
                        except asyncio.TimeoutError:
                            log.warning("command gave no answer in time: %s", comment["body"][:100])
                        self.answered.set()
                        self.dirty.set()
                    await self.call("DELETE", f"{self.repo}/issues/comments/{comment['id']}")
            except Exception as exc:
                log.warning("command poll failed: %r", exc)
                await asyncio.sleep(15)


async def run(jukebox):
    """Keep the link up for as long as the jukebox runs; a link that fell over is set up again."""
    while True:
        try:
            await _run(jukebox)
        except Exception:
            log.exception("GitHub link fell over, setting it up again")
        await asyncio.sleep(30)


async def _run(jukebox):
    headers = {"Authorization": f"Bearer {config.GITHUB_TOKEN}", "Accept": "application/vnd.github+json",
               "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "office-jukebox"}
    timeout = aiohttp.ClientTimeout(total=20)
    async with aiohttp.ClientSession(headers=headers, timeout=timeout, trust_env=True) as http:
        link = Link(jukebox, http)
        while True:
            try:
                state_issue, commands_issue = await link.find_issues()
                break
            except Exception as exc:
                log.warning("GitHub link not ready: %r", exc)
                await asyncio.sleep(30)
        log.info("GitHub link up on %s (state #%s, commands #%s)", config.GITHUB_REPO, state_issue, commands_issue)
        jukebox.listeners.append(link.dirty.set)
        link.dirty.set()
        tasks = [asyncio.create_task(link.publish(state_issue)), asyncio.create_task(link.poll(commands_issue))]
        try:
            # Both run for good; one of them ending means the link is broken.
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in tasks:
                if task.done() and not task.cancelled() and task.exception():
                    raise task.exception()
        finally:
            jukebox.listeners.remove(link.dirty.set)
            for task in tasks:
                task.cancel()
