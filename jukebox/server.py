"""HTTP + WebSocket front: the request page, the TV page and the JSON API."""
import asyncio
import hashlib
import io
import json
import logging
import signal
import time
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp
import segno
from aiohttp import web
from aiohttp.web_runner import GracefulExit

from . import config, github, music, slackbot, store
from .core import Jukebox, public

log = logging.getLogger(__name__)
WEB = Path(__file__).resolve().parent.parent / "web"
ART_DIR = config.DATA_DIR / "art"
_ART_HOSTS = (".googleusercontent.com", ".ytimg.com", ".ggpht.com")


def _fail(text, status=400):
    return web.json_response({"error": text}, status=status)


async def _body(request):
    try:
        body = await request.json()
    except ValueError:
        body = None
    return body if isinstance(body, dict) else {}


async def ws_handler(request):
    jb = request.app["jb"]
    ws = web.WebSocketResponse(heartbeat=30)
    await ws.prepare(request)
    await ws.send_json({"type": "state", **jb.snapshot()})
    if jb.net:
        await ws.send_json({"type": "net", **jb.net})
    jb.sockets.add(ws)
    try:
        async for message in ws:
            # The TV page reports how smoothly it is drawing, for whoever looks after it remotely.
            try:
                report = json.loads(message.data)
                if report.get("type") == "tv":
                    jb.tv = {"fps": float(report["fps"]), "width": int(report["width"]), "height": int(report["height"]),
                             "at": time.time()}
            except (TypeError, ValueError, KeyError, AttributeError):
                pass
    finally:
        jb.sockets.discard(ws)
    return ws


async def art(request):
    """Cover art, fetched once and then served from disk so the TV never waits on it."""
    url = request.query.get("u", "")
    parts = urlsplit(url)
    if parts.scheme != "https" or not ("." + (parts.hostname or "")).endswith(_ART_HOSTS):
        raise web.HTTPNotFound()
    path = ART_DIR / hashlib.sha1(url.encode()).hexdigest()
    if not path.exists():
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as http:
                async with http.get(url) as resp:
                    resp.raise_for_status()
                    data = await resp.read()
        except (aiohttp.ClientError, asyncio.TimeoutError):
            raise web.HTTPBadGateway()
        ART_DIR.mkdir(exist_ok=True)
        tmp = path.with_suffix(".part")
        tmp.write_bytes(data)
        tmp.replace(path)
    return web.FileResponse(path, headers={"Content-Type": "image/jpeg", "Cache-Control": "max-age=604800"})


async def qr(request):
    """The request address as a QR code, for the corner of the TV."""
    out = io.BytesIO()
    segno.make(request.app["jb"].snapshot()["url"], error="m").save(out, kind="svg", border=2, dark="#111", light="#fff")
    return web.Response(body=out.getvalue(), content_type="image/svg+xml", headers={"Cache-Control": "no-cache"})


async def api_state(request):
    return web.json_response(request.app["jb"].snapshot())


async def api_search(request):
    query = request.query.get("q", "").strip()
    if not query:
        return web.json_response([])
    try:
        found = await asyncio.to_thread(music.search, query)
        known = {t["id"] for t in store.most_requested(1000)}
        # Songs people asked for before come first, otherwise in the order of the search.
        return web.json_response(sorted(found, key=lambda t: t["id"] not in known))
    except Exception:
        log.exception("search failed")
        return _fail("Search failed - is the internet up?", 502)


async def api_request(request):
    jb, body = request.app["jb"], await _body(request)
    try:
        if body.get("track"):
            item, position = jb.add(body["track"], body.get("requester"))
        else:
            item, position = await jb.request_text(body.get("q"), body.get("requester"))
    except (ValueError, LookupError) as exc:
        return _fail(str(exc))
    except Exception:
        log.exception("request failed")
        return _fail("Search failed - is the internet up?", 502)
    return web.json_response({"track": public(item), "position": position})


async def api_remove(request):
    request.app["jb"].remove(request.match_info["qid"])
    return web.json_response({})


async def api_skip(request):
    await request.app["jb"].skip(by=(await _body(request)).get("name") or "someone who gave no name")
    return web.json_response({})


async def api_pause(request):
    jb, body = request.app["jb"], await _body(request)
    await jb.set_paused(body.get("paused", not jb.paused), by=body.get("name"))
    return web.json_response({})


async def api_volume(request):
    try:
        await request.app["jb"].set_volume((await _body(request)).get("volume"))
    except (TypeError, ValueError):
        return _fail("volume must be 0-100")
    return web.json_response({})


async def api_command(request):
    """Any remote-control command, in the same form the GitHub page sends it."""
    jb, body = request.app["jb"], await _body(request)
    try:
        text = await jb.command(body, body.get("name"))
    except (ValueError, LookupError, TypeError) as exc:
        return _fail(str(exc))
    except Exception:
        log.exception("command failed")
        return _fail("Something went wrong with that one.", 502)
    return web.json_response({"text": text})


async def _lifecycle(app):
    jb = app["jb"] = Jukebox()
    tasks = [asyncio.create_task(jb.run()), asyncio.create_task(jb.ticker()), asyncio.create_task(jb.system.watch()),
             asyncio.create_task(jb.keep_awake()), asyncio.create_task(jb.watch_net()), asyncio.create_task(music.keep_downloader_fresh())]
    if config.SLACK_BOT_TOKEN and config.SLACK_APP_TOKEN:
        tasks.append(asyncio.create_task(slackbot.run(jb)))
    if config.GITHUB_REPO and config.GITHUB_TOKEN:
        tasks.append(asyncio.create_task(github.run(jb)))
    def stop():
        # Stopping takes the player down too; what was playing is saved before that shows.
        # A second signal must not cut the shutdown short.
        if not jb.frozen:
            jb.freeze()
            # The server takes a while to let its open connections go; the jukebox itself stops
            # now, so it does not move on to other songs while going down.
            for task in tasks:
                task.cancel()
            raise GracefulExit()

    for sig in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(sig, stop)
    log.info("jukebox up: requests at %s, TV page at http://localhost:%s/tv", jb.snapshot()["url"], config.PORT)
    yield
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    await jb.player.close()


def _page(name):
    # Always checked against the file, so a browser never shows the page of an older version.
    return web.FileResponse(WEB / name, headers={"Cache-Control": "no-cache"})


def make_app():
    app = web.Application()
    app.cleanup_ctx.append(_lifecycle)
    app.add_routes([
        web.get("/", lambda r: _page("index.html")),
        web.get("/tv", lambda r: _page("tv.html")),
        web.get("/ws", ws_handler),
        web.get("/art", art),
        web.get("/qr.svg", qr),
        web.get("/api/state", api_state),
        web.get("/api/search", api_search),
        web.post("/api/request", api_request),
        web.delete("/api/queue/{qid}", api_remove),
        web.post("/api/command", api_command),
        web.post("/api/skip", api_skip),
        web.post("/api/pause", api_pause),
        web.post("/api/volume", api_volume),
    ])
    return app
