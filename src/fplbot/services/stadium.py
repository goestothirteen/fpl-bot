"""The stadium page's data feed: one JSON document for a whole league.

Pure, like the rest of `services/`: it takes the domain objects the live
engine already builds and flattens them into something a web page can draw
without knowing any FPL rules. Everything the page shows per player (minutes,
goals, bonus, how far off bonus, defensive contributions) is decided here so
the page stays a dumb renderer and this stays unit-testable.
"""
from __future__ import annotations

from datetime import UTC, datetime

from .models import Fixture, FixtureState, GamePhase, LiveTable, Player, PlayerLive, Team

# Defensive contributions needed for the +2, by position (GKs don't qualify).
DEFCON_TARGET = {2: 10, 3: 12, 4: 12}


def bonus_cut(fixture: Fixture) -> int | None:
    """The lowest BPS score that earns a bonus point in this fixture right now.

    FPL gives 3/2/1 to the top three, ties sharing the higher award, so a
    player earns something exactly when fewer than three players are strictly
    above him. That makes the third-highest score the line to reach (matching
    it is enough). With fewer than three scorers, everyone on the list is in.
    """
    scores = sorted((s for s in fixture.bps.values() if s > 0), reverse=True)
    if not scores:
        return None
    return scores[min(2, len(scores) - 1)]


def explain_lines(pl: PlayerLive) -> list[list]:
    """`[identifier, value, points]` for every stat that moved the score,
    summed across fixtures so a double gameweek reads as one line per stat."""
    totals: dict[str, list[int]] = {}
    for block in pl.explain or []:
        for stat in block.get("stats", []) or []:
            ident = stat.get("identifier")
            if not ident:
                continue
            row = totals.setdefault(ident, [0, 0])
            row[0] += stat.get("value", 0) or 0
            row[1] += stat.get("points", 0) or 0
    return [[ident, v, p] for ident, (v, p) in totals.items() if p != 0]


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z") if value else None


def build_payload(
    table: LiveTable,
    players: dict[int, Player],
    teams: dict[int, Team],
    live: dict[int, PlayerLive],
    fixtures: list[Fixture],
    *,
    next_deadline: datetime | None = None,
    next_event: int | None = None,
    now: datetime | None = None,
) -> dict:
    owned = sorted({p.element for r in table.rows for p in r.picks})

    fixtures_out = [
        {
            "id": f.id,
            "h": f.team_h,
            "a": f.team_a,
            "hs": f.team_h_score,
            "as": f.team_a_score,
            "min": f.minutes,
            "state": f.state.value,
            "ko": _iso(f.kickoff),
            "cut": bonus_cut(f) if f.state is FixtureState.LIVE else None,
        }
        for f in sorted(
            fixtures,
            key=lambda f: (f.kickoff or datetime.max.replace(tzinfo=UTC), f.id),
        )
    ]

    players_out: dict[str, dict] = {}
    live_out: dict[str, dict] = {}
    for element in owned:
        player = players.get(element)
        if player is None:
            continue
        players_out[str(element)] = {
            "n": player.web_name,
            "t": player.team,
            "p": player.element_type,
            "form": player.form,
            "tot": player.total_points,
            "cost": player.price,
            "st": player.status,
            "news": player.news,
        }
        pl = live.get(element)
        if pl is None:
            continue
        live_out[str(element)] = {
            "min": pl.minutes,
            "pts": pl.effective_points,
            "g": pl.goals,
            "a": pl.assists,
            "cs": pl.clean_sheets,
            "sv": pl.saves,
            "yc": pl.yellow_cards,
            "rc": pl.red_cards,
            "bps": pl.bps,
            "bonus": pl.bonus or pl.provisional_bonus,
            "prov": bool(pl.provisional_bonus),
            "dc": pl.defensive_contribution,
            "ex": explain_lines(pl),
        }

    managers_out = [
        {
            "id": r.entry_id,
            "team": r.team_name,
            "name": r.manager_name,
            "gw": r.gw_points,
            "total": r.live_total,
            "hit": r.transfer_cost,
            "chip": r.active_chip,
            "bench": r.bench_points,
            "to_play": r.to_play,
            "in_play": r.in_play,
            "played": r.played,
            "picks": [
                {
                    "el": p.element,
                    "pos": p.position,
                    "m": p.effective_multiplier,
                    "c": p.is_captain,
                    "v": p.is_vice_captain,
                    "in": p.subbed_in,
                    "out": p.subbed_out,
                }
                for p in sorted(r.picks, key=lambda p: p.position)
            ],
        }
        for r in table.ranked_gw()
    ]

    return {
        "v": 1,
        "league": {"id": table.league_id, "name": table.league_name},
        "event": table.event,
        "phase": table.phase.value,
        "lit": table.phase is GamePhase.LIVE,
        "bonus_confirmed": table.bonus_confirmed,
        "age": round(table.data_age_seconds),
        "now": _iso(now or datetime.now(UTC)),
        "next_deadline": _iso(next_deadline),
        "next_event": next_event,
        "defcon": {str(k): v for k, v in DEFCON_TARGET.items()},
        "teams": {
            str(t.id): {"s": t.short_name, "n": t.name, "c": t.code} for t in teams.values()
        },
        "fixtures": fixtures_out,
        "players": players_out,
        "live": live_out,
        "managers": managers_out,
    }
