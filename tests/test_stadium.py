"""The stadium page: its data feed, its league tokens and its two routes."""
from __future__ import annotations

from datetime import UTC, datetime

import orjson
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from conftest import fixture, live, pick

from fplbot.bot import keyboards
from fplbot.config import Settings
from fplbot.fpl.errors import UpstreamUnavailable
from fplbot.services.models import (
    GamePhase,
    LiveTable,
    ManagerLive,
    PlayerLive,
    Team,
)
from fplbot.services.stadium import bonus_cut, build_payload, explain_lines
from fplbot.web import stadium as web_stadium
from fplbot.web.stadium import league_from_token, league_token, stadium_link

BOT = "123456:test-token"


# ── tokens ─────────────────────────────────────────────────────────────────
def test_token_roundtrip_and_shape():
    token = league_token(166726, BOT)
    assert league_from_token(token, BOT) == 166726
    # Telegram only allows these in a startapp parameter.
    assert all(c.isalnum() or c in "_-" for c in token)


def test_token_rejects_forgeries():
    token = league_token(166726, BOT)
    sig = token.split("_", 1)[1]
    assert league_from_token(f"166727_{sig}", BOT) is None        # someone else's league
    assert league_from_token(token[:-1] + ("0" if token[-1] != "0" else "1"), BOT) is None
    assert league_from_token(token, "another-bot") is None
    for junk in ("", "166726", "_", "abc_def", "166726_", "9" * 13 + "_" + sig):
        assert league_from_token(junk, BOT) is None
    assert league_from_token(token, "") is None                  # unconfigured bot


def test_stadium_link_prefers_mini_app_then_plain_address():
    assert stadium_link(1, Settings(bot_token=BOT, stadium_url="", stadium_tg_link="")) is None
    plain = stadium_link(1, Settings(bot_token=BOT, stadium_url="https://h/stadium/", stadium_tg_link=""))
    assert plain == f"https://h/stadium/?t={league_token(1, BOT)}"
    both = Settings(bot_token=BOT, stadium_url="https://h/stadium", stadium_tg_link="https://t.me/b/app")
    assert stadium_link(1, both) == f"https://t.me/b/app?startapp={league_token(1, BOT)}"
    assert stadium_link(1, Settings(bot_token="", stadium_url="https://h/stadium")) is None


def _buttons(markup):
    return [b for row in markup.inline_keyboard for b in row]


def test_keyboard_swaps_teams_for_stadium_only_when_configured(monkeypatch):
    monkeypatch.setattr(keyboards, "stadium_link", lambda league_id: None)
    off = _buttons(keyboards.live_views(7, 3))
    assert any(b.callback_data == "teams:open:7:3" for b in off)
    assert not any(b.url for b in off)

    monkeypatch.setattr(keyboards, "stadium_link", lambda league_id: f"https://h/stadium/?t={league_id}")
    on = _buttons(keyboards.live_views(7, 3))
    assert [b.url for b in on if b.url] == ["https://h/stadium/?t=7"]
    assert not any((b.callback_data or "").startswith("teams:") for b in on)
    assert len(on) == len(off)            # same grid, one button replaced


# ── bonus line and points breakdown ────────────────────────────────────────
def test_bonus_cut_is_the_third_best_score():
    assert bonus_cut(fixture(1, 1, 2, bps={1: 30, 2: 25, 3: 20, 4: 12})) == 20
    assert bonus_cut(fixture(1, 1, 2, bps={1: 30, 2: 25, 3: 25, 4: 25})) == 25   # ties share
    assert bonus_cut(fixture(1, 1, 2, bps={1: 30, 2: 11})) == 11                 # fewer than three
    assert bonus_cut(fixture(1, 1, 2, bps={1: 0, 2: -3})) is None
    assert bonus_cut(fixture(1, 1, 2)) is None


def test_explain_lines_sum_across_fixtures_and_drop_zero_point_stats():
    pl = PlayerLive(element=1, minutes=180, points=9, explain=[
        {"fixture": 1, "stats": [
            {"identifier": "minutes", "value": 90, "points": 2},
            {"identifier": "goals_scored", "value": 1, "points": 4},
            {"identifier": "bps", "value": 22, "points": 0},
        ]},
        {"fixture": 2, "stats": [
            {"identifier": "minutes", "value": 90, "points": 2},
            {"identifier": "yellow_cards", "value": 1, "points": -1},
        ]},
    ])
    assert explain_lines(pl) == [["minutes", 180, 4], ["goals_scored", 1, 4], ["yellow_cards", 1, -1]]
    assert explain_lines(PlayerLive(element=1, minutes=0, points=0)) == []


# ── the payload ────────────────────────────────────────────────────────────
def _table(squad, phase=GamePhase.LIVE) -> LiveTable:
    def row(entry, gw, before):
        return ManagerLive(
            entry_id=entry, manager_name=f"Manager {entry}", team_name=f"Team {entry}",
            picks=list(squad), active_chip=None, transfer_cost=4 if entry == 2 else 0,
            season_total_before=before, gw_points=gw, bench_points=3,
            to_play=2, in_play=4, played=5,
        )
    return LiveTable(
        event=19, league_id=166726, league_name="Test League",
        rows=[row(1, 40, 900), row(2, 55, 800)], phase=phase, bonus_confirmed=False,
    )


def _teams():
    return {i: Team(id=i, name=f"Club {i}", short_name=f"C{i:02d}", code=100 + i) for i in range(1, 16)}


def test_payload_shape(squad, players):
    lives = {pid: live(pid, minutes=60, points=3, bps=10 + pid) for pid in players}
    lives[10] = PlayerLive(
        element=10, minutes=60, points=6, provisional_bonus=3, bps=40, goals=1,
        defensive_contribution=7,
        explain=[{"fixture": 1, "stats": [{"identifier": "goals_scored", "value": 1, "points": 4}]}],
    )
    fixtures = [
        fixture(2, 3, 4, started=False, provisional=False),
        fixture(1, 10, 11, provisional=False, bps={10: 40, 11: 21, 7: 20, 8: 5}),
    ]
    out = build_payload(
        _table(squad), players, _teams(), lives, fixtures,
        next_deadline=datetime(2026, 12, 26, 11, 0, tzinfo=UTC), next_event=20,
        now=datetime(2026, 12, 20, 15, 0, tzinfo=UTC),
    )

    assert out["v"] == 1 and out["event"] == 19
    assert out["league"] == {"id": 166726, "name": "Test League"}
    assert out["phase"] == "live" and out["lit"] is True and out["bonus_confirmed"] is False
    assert out["now"] == "2026-12-20T15:00:00Z"
    assert out["next_deadline"] == "2026-12-26T11:00:00Z" and out["next_event"] == 20
    assert out["defcon"] == {"2": 10, "3": 12, "4": 12}
    assert out["teams"]["10"] == {"s": "C10", "n": "Club 10", "c": 110}

    # Managers come in gameweek order, with every pick in squad order.
    assert [m["id"] for m in out["managers"]] == [2, 1]
    top = out["managers"][0]
    assert (top["gw"], top["total"], top["hit"]) == (55, 851, 4)
    assert (top["to_play"], top["in_play"], top["played"], top["bench"]) == (2, 4, 5, 3)
    assert [p["pos"] for p in top["picks"]] == list(range(1, 16))
    captain = next(p for p in top["picks"] if p["c"])
    assert captain == {"el": 10, "pos": 10, "m": 2, "c": True, "v": False, "in": False, "out": False}

    # Only owned players are shipped, keyed as strings for JSON.
    assert set(out["players"]) == {str(i) for i in range(1, 16)}
    assert out["players"]["10"]["p"] == 4 and out["players"]["10"]["cost"] == 5.0
    star = out["live"]["10"]
    assert star["pts"] == 9 and star["bonus"] == 3 and star["prov"] is True
    assert star["g"] == 1 and star["dc"] == 7 and star["ex"] == [["goals_scored", 1, 4]]

    # Fixtures run in kick-off order (ties by id); only live ones carry a bonus line.
    assert [f["id"] for f in out["fixtures"]] == [1, 2]
    assert out["fixtures"][0]["state"] == "live" and out["fixtures"][0]["cut"] == 20
    assert out["fixtures"][1]["state"] == "upcoming" and out["fixtures"][1]["cut"] is None

    orjson.dumps(out)        # the whole thing must serialise as is


def test_payload_lights_off_and_missing_data(squad, players):
    known = {k: v for k, v in players.items() if k != 15}      # a pick FPL no longer lists
    out = build_payload(_table(squad, GamePhase.FINALISED), known, _teams(), {}, [])
    assert out["lit"] is False and out["phase"] == "finalised"
    assert "15" not in out["players"] and out["live"] == {} and out["fixtures"] == []
    assert out["next_deadline"] is None
    assert len(out["managers"][0]["picks"]) == 15              # the pick itself is still listed


def test_subbed_players_report_their_effective_multiplier(squad, players):
    picks = [pick(p.element, p.position, p.multiplier, p.is_captain) for p in squad]
    picks[10].subbed_out = True            # a starting forward who did not play
    picks[14].subbed_in = True             # the last bench player comes on for him
    out = build_payload(_table(picks), players, _teams(), {}, [])
    by_pos = {p["pos"]: p for p in out["managers"][0]["picks"]}
    assert (by_pos[11]["m"], by_pos[11]["out"]) == (0, True)
    assert (by_pos[15]["m"], by_pos[15]["in"]) == (1, True)


# ── the routes ─────────────────────────────────────────────────────────────
class _Engine:
    """Stands in for LiveEngine; `build_feed` is patched, so it is never used."""


async def _client(monkeypatch, feed) -> TestClient:
    monkeypatch.setattr(web_stadium, "build_feed", feed)
    app = web.Application()
    web_stadium.setup(app, _Engine(), Settings(bot_token=BOT))
    client = TestClient(TestServer(app))
    await client.start_server()
    return client


async def test_page_is_served_with_caching_and_safety_headers(monkeypatch):
    async def feed(engine, league_id):
        return {"ok": True}

    client = await _client(monkeypatch, feed)
    try:
        resp = await client.get("/stadium/")
        assert resp.status == 200 and resp.content_type == "text/html"
        body = await resp.text()
        assert "<!doctype html>" in body.lower() and "api/league" in body
        csp = resp.headers["Content-Security-Policy"]
        assert "connect-src 'self'" in csp
        assert "frame-ancestors 'self' https://web.telegram.org" in csp   # Telegram Web only
        assert resp.headers["Referrer-Policy"] == "no-referrer"

        again = await client.get("/stadium/", headers={"If-None-Match": resp.headers["ETag"]})
        assert again.status == 304

        bare = await client.get("/stadium?t=abc", allow_redirects=False)
        assert bare.status == 302 and bare.headers["Location"] == "/stadium/?t=abc"
    finally:
        await client.close()


async def test_feed_needs_a_token_the_bot_issued_and_is_cached(monkeypatch):
    calls: list[int] = []

    async def feed(engine, league_id):
        calls.append(league_id)
        return {"league": league_id, "n": len(calls)}

    client = await _client(monkeypatch, feed)
    try:
        for bad in ("", "?t=5", "?t=5_deadbeef", f"?t=6_{league_token(5, BOT).split('_')[1]}"):
            resp = await client.get(f"/stadium/api/league{bad}")
            assert resp.status == 403 and await resp.json() == {"error": "bad_token"}
        assert calls == []

        good = f"/stadium/api/league?t={league_token(5, BOT)}"
        first = await client.get(good)
        assert first.status == 200 and await first.json() == {"league": 5, "n": 1}
        assert first.headers["Cache-Control"] == "no-store"
        second = await client.get(good)
        assert await second.json() == {"league": 5, "n": 1}      # reused, FPL not asked twice
        assert calls == [5]
    finally:
        await client.close()


async def test_feed_serves_the_last_good_copy_when_fpl_is_down(monkeypatch):
    state = {"down": True}

    async def feed(engine, league_id):
        if state["down"]:
            raise UpstreamUnavailable("fpl is updating")
        return {"league": league_id}

    client = await _client(monkeypatch, feed)
    try:
        url = f"/stadium/api/league?t={league_token(9, BOT)}"
        resp = await client.get(url)
        assert resp.status == 503 and await resp.json() == {"error": "fpl_unavailable"}

        state["down"] = False
        assert (await client.get(url)).status == 200

        state["down"] = True
        monkeypatch.setattr(web_stadium, "FEED_TTL", 0.0)        # force a rebuild attempt
        stale = await client.get(url)
        assert stale.status == 200 and await stale.json() == {"league": 9}
    finally:
        await client.close()


async def test_feed_hides_unexpected_errors(monkeypatch):
    async def feed(engine, league_id):
        raise RuntimeError("boom with details")

    client = await _client(monkeypatch, feed)
    try:
        resp = await client.get(f"/stadium/api/league?t={league_token(9, BOT)}")
        assert resp.status == 500 and await resp.json() == {"error": "server_error"}
    finally:
        await client.close()
