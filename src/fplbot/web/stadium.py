"""The stadium page: a single static HTML file plus one JSON endpoint.

It rides on the aiohttp server the bot already runs for `/healthz`, so there
is no second process and nothing to build. The page is hand-written
(`static/stadium.html`), the phone does all the drawing, and the feed is the
same cached FPL data every other view uses.

Access: the feed only answers for a league token the bot itself issued (an
HMAC of the league id, keyed off the bot token). Everything served is public
FPL data, so the token is not protecting a secret. It is there so the endpoint
cannot be used as an open FPL proxy for arbitrary league ids.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import time
from pathlib import Path

import orjson
from aiohttp import web

from ..config import Settings, get_settings
from ..fpl.errors import FPLError
from ..logging_conf import get_logger
from ..services.live import LiveEngine
from ..services.parsing import parse_game_state
from ..services.stadium import build_payload

log = get_logger(__name__)

PAGE = Path(__file__).parent / "static" / "stadium.html"
FEED_TTL = 15.0          # seconds one built payload is reused for
TOKEN_SIG_LEN = 20

ENGINE = web.AppKey("stadium_engine", LiveEngine)
SETTINGS = web.AppKey("stadium_settings", Settings)
STATE = web.AppKey("stadium_state", dict)   # page bytes, feed cache and locks

CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline' https://telegram.org; "
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
    "font-src https://fonts.gstatic.com; "
    "img-src 'self' data: https://fantasy.premierleague.com https://resources.premierleague.com; "
    "connect-src 'self'; "
    # Telegram Web shows Mini Apps in a frame; nobody else has a reason to.
    "frame-ancestors 'self' https://web.telegram.org https://*.telegram.org"
)


# ── league tokens ──────────────────────────────────────────────────────────
def _key(bot_token: str) -> bytes:
    return hmac.new(bot_token.encode(), b"fplbot-stadium", hashlib.sha256).digest()


def league_token(league_id: int, bot_token: str) -> str:
    """`<league>_<signature>`: letters, digits and underscore only, so it is a
    legal Telegram `startapp` parameter as well as a query string value."""
    sig = hmac.new(_key(bot_token), str(int(league_id)).encode(), hashlib.sha256).hexdigest()
    return f"{int(league_id)}_{sig[:TOKEN_SIG_LEN]}"


def league_from_token(token: str, bot_token: str) -> int | None:
    head, sep, _sig = (token or "").partition("_")
    if not sep or not head.isdigit() or len(head) > 12 or not bot_token:
        return None
    if not hmac.compare_digest(league_token(int(head), bot_token), token):
        return None
    return int(head)


def stadium_link(league_id: int, settings: Settings | None = None) -> str | None:
    """Where the "Stadium" button should point, or None when the page has not
    been given a public address yet (the caller then keeps the old button).

    A `t.me/<bot>/<app>` link opens the page as a Telegram Mini App; a plain
    https address opens it in Telegram's in-app browser. Either way it opens
    for the person who tapped and posts nothing to the chat.
    """
    s = settings or get_settings()
    if not s.bot_token:
        return None
    token = league_token(league_id, s.bot_token)
    if s.stadium_tg_link:
        return f"{s.stadium_tg_link.rstrip('/')}?startapp={token}"
    if s.stadium_url:
        return f"{s.stadium_url.rstrip('/')}/?t={token}"
    return None


# ── handlers ───────────────────────────────────────────────────────────────
async def build_feed(engine: LiveEngine, league_id: int) -> dict:
    event = await engine.resolve_event()
    table = await engine.build_table(league_id, event)
    players, teams, live, fixtures, _provisional, _age = await engine.snapshot(event)
    state = parse_game_state(await engine.client.bootstrap())
    return build_payload(
        table, players, teams, live, fixtures,
        next_deadline=state.next_deadline, next_event=state.next_event,
    )


def _json(body: bytes, status: int = 200) -> web.Response:
    return web.Response(
        body=body, status=status, content_type="application/json",
        headers={"Cache-Control": "no-store"},
    )


async def _page(request: web.Request) -> web.Response:
    state = request.app[STATE]
    if state["page"] is None:
        body = PAGE.read_bytes()
        state["page"] = (body, '"' + hashlib.sha256(body).hexdigest()[:16] + '"')
    body, etag = state["page"]
    headers = {
        "Cache-Control": "no-cache",
        "ETag": etag,
        "Content-Security-Policy": CSP,
        "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff",
    }
    if request.headers.get("If-None-Match") == etag:
        return web.Response(status=304, headers=headers)
    return web.Response(body=body, content_type="text/html", charset="utf-8", headers=headers)


async def _redirect(request: web.Request) -> web.Response:
    query = f"?{request.query_string}" if request.query_string else ""
    raise web.HTTPFound(f"{request.path}/{query}")


async def _feed(request: web.Request) -> web.Response:
    settings = request.app[SETTINGS]
    league_id = league_from_token(request.query.get("t", ""), settings.bot_token)
    if league_id is None:
        return _json(orjson.dumps({"error": "bad_token"}), status=403)

    cache: dict[int, tuple[float, bytes]] = request.app[STATE]["cache"]
    locks: dict[int, asyncio.Lock] = request.app[STATE]["locks"]
    hit = cache.get(league_id)
    if hit and time.monotonic() - hit[0] < FEED_TTL:
        return _json(hit[1])

    async with locks.setdefault(league_id, asyncio.Lock()):
        hit = cache.get(league_id)
        if hit and time.monotonic() - hit[0] < FEED_TTL:
            return _json(hit[1])
        try:
            payload = await build_feed(request.app[ENGINE], league_id)
        except FPLError as exc:
            log.warning("stadium.feed_unavailable", league=league_id, error=str(exc))
            if hit:        # an old picture beats an error page
                return _json(hit[1])
            return _json(orjson.dumps({"error": "fpl_unavailable"}), status=503)
        except Exception:  # noqa: BLE001 - never leak a traceback to the page
            log.exception("stadium.feed_failed", league=league_id)
            if hit:
                return _json(hit[1])
            return _json(orjson.dumps({"error": "server_error"}), status=500)
        body = orjson.dumps(payload)
        cache[league_id] = (time.monotonic(), body)
        return _json(body)


def setup(app: web.Application, engine: LiveEngine, settings: Settings) -> None:
    """Mount the page and its feed under `/stadium/` on an existing app."""
    app[ENGINE] = engine
    app[SETTINGS] = settings
    app[STATE] = {"page": None, "cache": {}, "locks": {}}
    app.router.add_get("/stadium", _redirect)
    app.router.add_get("/stadium/", _page)
    app.router.add_get("/stadium/api/league", _feed)
