"""Rendering domain objects into Telegram HTML.

Telegram has no table markup. <pre> is the only thing that aligns columns, but
it renders in the small code font and reads like a code snippet, so every view
here uses ordinary proportional text: a bold title line per row, then an
indented detail line. Nothing in this module emits <pre>.
"""
from __future__ import annotations

import html
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from ..services import value as value_svc
from ..services.analysis import Award, Ownership
from ..services.models import (
    FixtureState,
    GamePhase,
    LiveTable,
    ManagerLive,
    Player,
    PlayerLive,
)
from ..services.value import SquadValue, money

CHIP_LABEL = {
    "3xc": "TC",
    "bboost": "BB",
    "freehit": "FH",
    "wildcard": "WC",
    "manager": "AM",
}


def esc(text: str) -> str:
    return html.escape(text, quote=False)


def clip(text: str, width: int) -> str:
    text = text.strip()
    return text if len(text) <= width else text[: width - 1] + "…"


def _age_footer(table: LiveTable) -> str:
    bits = []
    if table.data_age_seconds > 90:
        bits.append(f"data {int(table.data_age_seconds // 60)}m old")
    if not table.bonus_confirmed:
        bits.append("bonus provisional")
    if table.phase is GamePhase.LIVE:
        bits.append("live")
    return " · ".join(bits)


def _summary(rows: list[ManagerLive]) -> list[str]:
    """The one-glance numbers a fixed-width table has no room for."""
    out: list[str] = []
    if len(rows) > 1:
        gap = rows[0].live_total - rows[1].live_total
        leader = clip(rows[0].team_name, 24)
        out.append(f"{leader} leads by {gap}" if gap else f"{leader} level at the top")
    out.append(f"avg {sum(r.gw_points for r in rows) / len(rows):.1f}")
    if bench := sum(r.bench_points for r in rows):
        out.append(f"{bench} benched")
    if on_pitch := sum(r.in_play for r in rows):
        out.append(f"{on_pitch} on the pitch")
    return out


MEDALS = {1: "🥇", 2: "🥈", 3: "🥉"}


def render_live_cards(
    table: LiveTable,
    players: dict[int, Player] | None = None,
    live: dict[int, PlayerLive] | None = None,
    limit: int = 25,
) -> str:
    """One block per manager, in ordinary proportional text.

    Telegram has no table markup — <pre> is the only thing that aligns columns,
    and it renders in the small code font. This trades the alignment away to get
    normal-sized text and untruncated team names.
    """
    rows = table.ranked_gw()[:limit]
    head = f"⚡ <b>{esc(table.league_name)}</b> · GW{table.event} only"
    if not rows:
        return f"{head}\nNo managers here yet — <code>/link</code> a league."

    blocks = []
    for i, r in enumerate(rows, 1):
        rank = MEDALS.get(i, f"<b>{i}</b>")
        title = f"{rank} <b>{esc(clip(r.team_name, 28))}</b> — <b>{r.gw_points}</b>"
        chip = CHIP_LABEL.get(r.active_chip or "", "")
        if chip:
            title += f" · {chip}"

        bits = []
        if chip and r.chip_points:
            # Split the chip out: a boosted score can't be compared like-for-like
            # against someone who didn't play one.
            bits.append(f"{r.base_points} base")
            bits.append(f"+{r.chip_points} {chip}")
        # The manager's real name comes free from the standings endpoint and
        # answers "whose team is that?" without anyone assigning anything.
        if r.manager_name and r.manager_name != "?":
            bits.append(clip(r.manager_name, 22))
        if r.captain_element:
            bits.append(f"C {r.captain_points}" if r.captain_played else "C not started")
        bits.append(f"{r.remaining} to play" if r.remaining else "all played")
        if r.transfer_cost:
            bits.append(f"−{r.transfer_cost} hit")
        if r.predicted_subs:
            bits.append("↑ incl. bench sub")
        blocks.append(f"{title}\n     {esc(' · '.join(bits))}")

    out = f"{head}\n\n" + "\n\n".join(blocks)
    if summary := _summary(rows):
        out += f"\n\n{esc(' · '.join(summary))}"
    if age := _age_footer(table):
        out += f"\n<i>{esc(age)}</i>"
    return out


def render_season_table(table: LiveTable, limit: int = 25) -> str:
    """Cumulative season standings — the running total, not this gameweek."""
    rows = table.ranked()[:limit]
    head = f"🏆 <b>{esc(table.league_name)}</b> · season after GW{table.event}"
    if not rows:
        return f"{head}\nNo managers here yet — <code>/link</code> a league."

    blocks = []
    for i, r in enumerate(rows, 1):
        rank = MEDALS.get(i, f"<b>{i}</b>")
        title = f"{rank} <b>{esc(clip(r.team_name, 28))}</b> — <b>{r.live_total}</b>"
        bits = []
        if r.manager_name and r.manager_name != "?":
            bits.append(clip(r.manager_name, 22))
        bits.append(f"GW{table.event} {r.gw_points:+d}")
        gap = rows[0].live_total - r.live_total
        if gap:
            bits.append(f"{gap} behind")
        blocks.append(f"{title}\n     {esc(' · '.join(bits))}")

    out = f"{head}\n\n" + "\n\n".join(blocks)
    if age := _age_footer(table):
        out += f"\n<i>{esc(age)}</i>"
    return out


def render_remaining_detail(
    table: LiveTable, players: dict[int, Player], limit: int = 25
) -> str:
    """Who each manager is still waiting on, by name."""
    rows = sorted(table.ranked_gw()[:limit], key=lambda r: (-r.remaining, -r.gw_points))
    head = f"⏳ <b>Still to come</b> · GW{table.event}"
    if not table.team_state:
        return f"{head}\nNo fixture data yet."

    blocks = []
    for r in rows:
        waiting, on_pitch = [], []
        for pick in r.picks:
            if pick.effective_multiplier == 0:
                continue
            player = players.get(pick.element)
            if player is None:
                continue
            state = table.team_state.get(player.team)
            tag = player.web_name + ("ⓒ" if pick.is_captain else "")
            if state is FixtureState.UPCOMING:
                waiting.append(tag)
            elif state is FixtureState.LIVE:
                on_pitch.append(tag)

        title = f"<b>{esc(clip(r.team_name, 28))}</b>"
        if not waiting and not on_pitch:
            blocks.append(f"{title}\n     ✅ all played")
            continue
        detail = []
        if on_pitch:
            detail.append(f"▶️ on now: {esc(', '.join(on_pitch))}")
        if waiting:
            detail.append(f"⏳ to come ({len(waiting)}): {esc(', '.join(waiting))}")
        blocks.append(title + "\n     " + "\n     ".join(detail))

    return f"{head}\n\n" + "\n\n".join(blocks) + "\n\n<i>ⓒ = captain</i>"


def render_edge(table: LiveTable, players: dict[int, Player], limit: int = 25) -> str:
    """Each manager's starters split by who else owns them.

    Points already banked can't be changed; what decides the rest of the
    gameweek is who is left to play. A remaining player nobody else owns is
    pure gain on the league — one everyone owns cancels out however much he
    hauls. Worth separating, and not something the points-scored differential
    view can tell you.

    Players who have already played stay on the view, with the same ownership
    counts, so "who owned what" is still answerable on a Wednesday. Once the
    whole gameweek is done the view becomes that ownership picture outright,
    and it stays up until the next deadline rolls the gameweek over.
    """
    rows = table.ranked_gw()[:limit]
    if not table.team_state:
        return f"🔮 <b>Where you can still gain</b> · GW{table.event}\nNo fixture data yet."

    def starters(r: ManagerLive) -> tuple[list[tuple[int, bool]], list[tuple[int, bool]]]:
        """(still to play, already played) as (element, is_captain) pairs."""
        todo, done = [], []
        for pick in r.picks:
            if pick.effective_multiplier == 0:
                continue
            player = players.get(pick.element)
            if player is None:
                continue
            if table.team_state.get(player.team) in (FixtureState.UPCOMING, FixtureState.LIVE):
                todo.append((pick.element, pick.is_captain))
            else:
                done.append((pick.element, pick.is_captain))
        return todo, done

    # Fixture state is shared across the league — if he hasn't played for you,
    # he hasn't played for anyone — so counting owners over every starter gives
    # the same number as counting over the ones still to play.
    split = {r.entry_id: starters(r) for r in rows}
    owners: dict[int, int] = {}
    for todo, done in split.values():
        for element, _ in todo + done:
            owners[element] = owners.get(element, 0) + 1

    total = len(rows)
    finished = not any(todo for todo, _ in split.values())

    def tag(element: int, is_cap: bool) -> str:
        name = players[element].web_name
        return f"{name} ⓒ" if is_cap else name

    def buckets(items: list[tuple[int, bool]]) -> list[str]:
        mine = [tag(e, c) for e, c in items if owners.get(e) == 1]
        some = [f"{tag(e, c)} ×{owners[e]}" for e, c in items if 1 < owners.get(e, 0) < total]
        everyone = [tag(e, c) for e, c in items if owners.get(e) == total and total > 1]
        detail = []
        if mine:
            detail.append(f"🔥 only you: {esc(', '.join(mine))}")
        if some:
            detail.append(f"◐ shared: {esc(', '.join(some))}")
        if everyone:
            detail.append(f"⚖️ everyone: {esc(', '.join(everyone))}")
        return detail

    def played_line(items: list[tuple[int, bool]], with_everyone: bool) -> str | None:
        bits = []
        for e, c in items:
            n = owners.get(e, 0)
            if n == 1:
                bits.append(f"🔥{tag(e, c)}")
            elif n < total:
                bits.append(f"{tag(e, c)} ×{n}")
            elif with_everyone:
                bits.append(f"{tag(e, c)} ⚖️")
        return f"✅ played: {esc(', '.join(bits))}" if bits else None

    def unique(items: list[tuple[int, bool]]) -> int:
        return sum(1 for e, _ in items if owners.get(e) == 1)

    def build(detail_level: int) -> str:
        """2 = everything, 1 = drop template players from the played line,
        0 = drop the played line. Telegram caps a message at 4096 characters."""
        blocks = []
        for r in rows:
            todo, done = split[r.entry_id]
            name = f"<b>{esc(clip(r.team_name, 28))}</b>"
            if not todo and not done:
                blocks.append(f"{name}\n     no team data")
                continue
            if finished:
                title = f"{name} — <b>{unique(done)}</b> unique of {len(done)}"
                lines = buckets(done)
            else:
                if todo:
                    title = f"{name} — <b>{unique(todo)}</b> unique of {len(todo)} left"
                else:
                    title = f"{name} — all played"
                lines = buckets(todo)
                played = played_line(done, detail_level >= 2) if detail_level >= 1 else None
                if played:
                    lines.append(played)
            blocks.append(title + "".join(f"\n     {line}" for line in lines))

        if finished:
            head = f"🔮 <b>Who owned what</b> · GW{table.event} · all played"
            foot = ("<i>🔥 nobody else started him\n"
                    "◐ ×n = how many managers started him\n"
                    "⚖️ everyone started him, so he cancelled out\n"
                    "ⓒ = captain, counted double\n"
                    "Stays up until the next deadline.</i>")
        else:
            head = f"🔮 <b>Where you can still gain</b> · GW{table.event}"
            foot = ("<i>🔥 nobody else has him — every point is a point gained\n"
                    "◐ ×n = how many managers have him\n"
                    "⚖️ everyone has him, so he cancels out\n"
                    "ⓒ = captain, counts double</i>")
        return f"{head}\n\n" + "\n\n".join(blocks) + f"\n\n{foot}"

    text = build(2)
    for level in (1, 0):
        if len(text) <= 4000:
            break
        text = build(level)
    return text


def render_differentials(
    diffs: list[tuple[Ownership, int]], players: dict[int, Player], limit: int = 12
) -> str:
    if not diffs:
        return "Nobody in this league owns a differential right now — you're all the same person."
    blocks = []
    for own, pts in diffs[:limit]:
        name = players[own.element].web_name if own.element in players else str(own.element)
        owners = ", ".join(clip(o, 20) for o in own.owners[:3])
        cap = " ©️" if own.captains else ""
        blocks.append(f"<b>{esc(name)}</b>{cap} — <b>{pts}</b>\n     {esc(owners)}")
    return (
        "💎 <b>Differentials</b> · owned by ≤2 managers\n\n"
        + "\n\n".join(blocks)
        + "\n\n<i>©️ = captained by an owner</i>"
    )


def render_captains(
    spread: list[tuple[int, list[str], int]], players: dict[int, Player]
) -> str:
    if not spread:
        return "No captains set yet."
    blocks = []
    for element, teams, pts in spread:
        name = players[element].web_name if element in players else str(element)
        owned = ", ".join(clip(t, 20) for t in teams)
        plural = "s" if len(teams) != 1 else ""
        blocks.append(
            f"©️ <b>{esc(name)}</b> — <b>{pts}</b>\n"
            f"     {len(teams)} team{plural} · {esc(owned)}"
        )
    return "©️ <b>Captains</b> · who backed whom\n\n" + "\n\n".join(blocks)


def render_bench(rows: list[ManagerLive], limit: int = 12) -> str:
    if not rows:
        return "No bench data yet."
    total = sum(r.bench_points for r in rows)
    blocks = []
    for r in rows[:limit]:
        who = clip(r.manager_name, 22) if r.manager_name and r.manager_name != "?" else ""
        note = "nothing wasted" if not r.bench_points else f"{r.bench_points} left behind"
        detail = " · ".join(x for x in (who, note) if x)
        blocks.append(
            f"<b>{esc(clip(r.team_name, 28))}</b> — <b>{r.bench_points}</b>\n     {esc(detail)}"
        )
    return (
        "🪑 <b>Points on the bench</b>\n\n"
        + "\n\n".join(blocks)
        + f"\n\n<i>{total} points wasted across the league</i>"
    )


def render_awards(awards: list[Award]) -> str:
    if not awards:
        return "No awards yet — the gameweek hasn't produced any heroes or villains."
    lines = [f"{a.title}\n  <b>{esc(a.winner)}</b> — {esc(a.detail)}" for a in awards]
    return "<b>Gameweek awards</b>\n\n" + "\n\n".join(lines)


def render_deadline(deadline: datetime, tz_name: str) -> str:
    tz = ZoneInfo(tz_name)
    local = deadline.astimezone(tz)
    delta = deadline - datetime.now(UTC)
    if delta.total_seconds() < 0:
        return "The deadline has passed. Teams are locked."
    days, rem = divmod(int(delta.total_seconds()), 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    parts = [f"{days}d" if days else "", f"{hours}h" if hours or days else "", f"{minutes}m"]
    countdown = " ".join(p for p in parts if p)
    return (
        f"⏰ <b>Deadline in {countdown}</b>\n"
        f"{local:%a %d %b, %H:%M} ({tz_name})"
    )


def render_player_events(events: list[str]) -> str:
    return "\n".join(events)


def player_line(p: Player, live: PlayerLive | None = None) -> str:
    flag = "" if not p.flagged else {"d": "🟡", "i": "🔴", "s": "🟥", "u": "⛔"}.get(p.status, "⚠️")
    pts = f" · {live.effective_points} pts" if live else ""
    return f"{flag}<b>{esc(p.web_name)}</b> £{p.price:.1f}m · {p.selected_by_percent:.1f}% owned{pts}"


# ── wagers ─────────────────────────────────────────────────────────────────
def _money_line(cents: int) -> str:
    from ..services.wager import money
    return money(cents)


def render_wager_week(ledger, event: int) -> str:  # noqa: ANN001
    """One gameweek's damage, with each manager's running total."""
    rows = ledger.by_event.get(event)
    if not rows:
        return f"No settled result for GW{event} yet."
    head = f"💰 <b>{esc(ledger.league_name)}</b> · GW{event} settlement"
    if event in ledger.provisional:
        head += (
            f"\n<i>GW{event} provisional — bonus assigned, awaiting FPL final "
            "confirmation. These amounts can still change.</i>"
        )
    blocks = []
    for r in rows:
        rank = MEDALS.get(r.position, f"<b>{r.position}</b>")
        title = (f"{rank} <b>{esc(clip(r.team_name, 28))}</b> — "
                 f"<b>{_money_line(r.amount)}</b>")
        bits = [f"{r.points} pts"]
        if r.manager_name:
            bits.append(clip(r.manager_name, 22))
        bits.append(f"balance {_money_line(r.balance)}")
        blocks.append(f"{title}\n     {esc(' · '.join(bits))}")
    return f"{head}\n\n" + "\n\n".join(blocks)


def render_wager_table(ledger) -> str:  # noqa: ANN001
    """Cumulative standings — who is up and who is down, overall."""
    head = f"💰 <b>{esc(ledger.league_name)}</b> · wager balances"
    if not ledger.events:
        return (
            f"{head}\n\nNo gameweek has been settled yet. Balances appear once "
            "FPL marks a gameweek final."
        )

    final = ledger.final_balances
    ordered = sorted(final.items(), key=lambda t: (-t[1], t[0]))
    blocks = []
    for i, (entry_id, cents) in enumerate(ordered, 1):
        team, manager = ledger.names.get(entry_id, (str(entry_id), ""))
        rank = MEDALS.get(i, f"<b>{i}</b>")
        title = f"{rank} <b>{esc(clip(team, 28))}</b> — <b>{_money_line(cents)}</b>"
        bits = []
        if manager:
            bits.append(clip(manager, 22))
        if ledger.season_amounts:
            weekly = ledger.balances.get(entry_id, 0)
            season = ledger.season_amounts.get(entry_id, 0)
            bits.append(f"weekly {_money_line(weekly)}")
            bits.append(f"season {_money_line(season)}")
        blocks.append(f"{title}\n     {esc(' · '.join(bits))}" if bits else title)

    span = (f"GW{ledger.events[0]}" if len(ledger.events) == 1
            else f"GW{ledger.events[0]}–{ledger.events[-1]}")
    foot = f"<i>{span} · {len(ledger.events)} gameweek(s) settled"
    foot += " · season adjustment applied</i>" if ledger.season_amounts else "</i>"
    foot += "\n<i><code>/tally</code> for the week-by-week table.</i>"
    if ledger.provisional:
        weeks = ", ".join(f"GW{e}" for e in sorted(ledger.provisional))
        foot += (
            f"\n<i>⏳ {weeks} provisional — bonus assigned, awaiting FPL final "
            "confirmation. These amounts can still change.</i>"
        )
    return f"{head}\n\n" + "\n\n".join(blocks) + f"\n\n{foot}"


def render_settlement(ledger, payments: list[tuple[int, int, int]]) -> str:  # noqa: ANN001
    """Who pays whom, netted down to the fewest transfers."""
    head = f"🧾 <b>{esc(ledger.league_name)}</b> · final settlement"
    if not payments:
        return f"{head}\n\nEverything nets to zero — nobody owes anybody."
    lines = []
    for payer, payee, cents in payments:
        from_team = ledger.names.get(payer, (str(payer), ""))[0]
        to_team = ledger.names.get(payee, (str(payee), ""))[0]
        from ..services.wager import money
        lines.append(
            f"<b>{esc(clip(from_team, 24))}</b> → <b>{esc(clip(to_team, 24))}</b>"
            f"\n     {money(cents, signed=False)}"
        )
    return (
        f"{head}\n\n" + "\n\n".join(lines)
        + f"\n\n<i>{len(payments)} transfer(s) clears every balance</i>"
    )


def render_squad_values(league_name: str, event: int, values: list[SquadValue],
                        limit: int = 25, unreachable: int = 0) -> str:
    """Team value per manager — richest first — with how they got there."""
    head = f"💷 <b>{esc(league_name)}</b> · team value after GW{event}"
    rows = value_svc.ranked(values)[:limit]
    if not rows:
        return f"{head}\n\nNo value data yet — FPL writes it after the first deadline."

    blocks = []
    for i, v in enumerate(rows, 1):
        rank = MEDALS.get(i, f"<b>{i}</b>")
        title = f"{rank} <b>{esc(clip(v.team_name, 28))}</b> — <b>{money(v.value)}</b>"

        line1 = []
        if v.manager_name and v.manager_name != "?":
            line1.append(clip(v.manager_name, 22))
        line1.append(f"squad {money(v.squad)}")
        line1.append(f"bank {money(v.bank)}")
        line1.append(f"{money(v.profit, signed=True)} since GW1")
        if v.week_delta is not None and v.week_delta:
            arrow = "▲" if v.week_delta > 0 else "▼"
            line1.append(f"{arrow} {money(abs(v.week_delta))} this week")

        line2 = [f"{v.transfers} transfer{'s' if v.transfers != 1 else ''}"]
        line2.append(f"−{v.hits} in hits" if v.hits else "no hits")
        if v.held_buys:
            line2.append(f"buys {money(v.buy_gain, signed=True)}")
            if best := v.best_buy:
                line2.append(f"best {clip(best.name, 12)} {money(best.gain, signed=True)}")
            if worst := v.worst_buy:
                line2.append(f"worst {clip(worst.name, 12)} {money(worst.gain, signed=True)}")

        blocks.append(
            f"{title}\n     {esc(' · '.join(line1))}\n     {esc(' · '.join(line2))}"
        )

    out = f"{head}\n\n" + "\n\n".join(blocks)
    summary = []
    if len(rows) > 1:
        gap = rows[0].value - rows[-1].value
        summary.append(f"richest to poorest {money(gap)}")
    summary.append(f"league average {money(round(sum(v.value for v in rows) / len(rows)))}")
    if hits := sum(v.hits for v in rows):
        summary.append(f"{hits} pts paid in hits")
    out += f"\n\n{esc(' · '.join(summary))}"
    out += ("\n<i>Team value = squad at selling prices + bank, as FPL reports it. "
            "“Buys” is how far the players each manager bought and still holds have moved "
            "since they paid for them.</i>")
    if unreachable:
        out += f"\n<i>{unreachable} manager(s) couldn't be reached — FPL is flaky right now.</i>"
    return out
