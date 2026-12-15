"""The Edge view: ownership stays visible after players have played."""
from __future__ import annotations

from conftest import pick, player

from fplbot.bot.formatting import render_edge
from fplbot.services.models import FixtureState, GamePhase, LiveTable, ManagerLive


def manager(eid: int, name: str, elements: list[int], captain: int) -> ManagerLive:
    picks = [pick(e, i + 1, 2 if e == captain else 1, captain=e == captain)
             for i, e in enumerate(elements)]
    return ManagerLive(
        entry_id=eid, manager_name=name, team_name=name, picks=picks,
        active_chip=None, transfer_cost=0, season_total_before=0,
        captain_element=captain,
    )


# Each player is his own club, so team id == player id.
PLAYERS = {pid: player(pid, team=pid, etype=3) for pid in range(1, 30)}
ROWS = [
    manager(1, "Alpha", [1, 2, 3, 4], captain=1),
    manager(2, "Bravo", [1, 2, 5, 6], captain=2),
    manager(3, "Charlie", [1, 7, 5, 8], captain=7),
]


def table(state: dict[int, FixtureState]) -> LiveTable:
    return LiveTable(event=7, league_id=1, league_name="Test", rows=ROWS,
                     phase=GamePhase.LIVE, team_state=state)


def block(text: str, team: str) -> str:
    return next(b for b in text.split("\n\n") if b.startswith(f"<b>{team}</b>"))


def test_midweek_keeps_played_players_with_their_counts():
    state = {pid: FixtureState.FINISHED for pid in PLAYERS}
    state[3] = state[4] = state[5] = FixtureState.UPCOMING
    text = render_edge(table(state), PLAYERS)

    assert "Where you can still gain" in text
    alpha = block(text, "Alpha")
    assert "<b>2</b> unique of 2 left" in alpha
    assert "🔥 only you: P3, P4" in alpha
    # already played, still listed: P1 by everyone, P2 by two
    assert "✅ played: P1 ⓒ ⚖️, P2 ×2" in alpha

    bravo = block(text, "Bravo")
    assert "◐ shared: P5 ×2" in bravo
    assert "🔥P6" in bravo


def test_finished_gameweek_shows_full_ownership_instead_of_nothing_left():
    state = {pid: FixtureState.CONFIRMED for pid in PLAYERS}
    text = render_edge(table(state), PLAYERS)

    assert "Who owned what" in text and "GW7" in text
    assert "nothing left" not in text
    alpha = block(text, "Alpha")
    assert "<b>2</b> unique of 4" in alpha
    assert "🔥 only you: P3, P4" in alpha
    assert "◐ shared: P2 ×2" in alpha
    assert "⚖️ everyone: P1 ⓒ" in alpha
    charlie = block(text, "Charlie")
    assert "🔥 only you: P7 ⓒ, P8" in charlie


def test_manager_done_while_others_wait():
    state = {pid: FixtureState.FINISHED for pid in PLAYERS}
    state[8] = FixtureState.LIVE
    text = render_edge(table(state), PLAYERS)
    assert "Alpha</b> — all played" in text
    assert "<b>1</b> unique of 1 left" in block(text, "Charlie")


def test_big_league_stays_inside_one_telegram_message():
    rows = [manager(i, f"Team number {i}", [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 10 + i], captain=1)
            for i in range(1, 19)]
    players = {pid: player(pid, team=pid, etype=3, name="Longsurname") for pid in range(1, 30)}
    state = {pid: FixtureState.FINISHED for pid in players}
    state[1] = FixtureState.UPCOMING
    t = LiveTable(event=7, league_id=1, league_name="Test", rows=rows,
                  phase=GamePhase.LIVE, team_state=state)
    assert len(render_edge(t, players)) <= 4096
