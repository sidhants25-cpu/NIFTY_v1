"""Run the paper-trading desk for one session.

Usage:  python -m scripts.run_desk
Needs .env (UPSTOX_ACCESS_TOKEN, OpenCode Go settings). With the default
DESK_TRADER_BACKEND=interactive, keep a Claude Code session open in this folder
running `/loop 1m /desk-round` so each head-trader request gets a decision.

Every minute: a snapshot, then the trade ideas (built, re-priced and checked),
then the mesh's Python side (orders, watches, wakes; never waits on a model), then its model
calls whenever the previous ones have finished. Every 10 seconds:
marks, stops, targets and kill switches. The feed is supervised: restarted if it dies, and
while it is down the open legs are marked from REST quotes.
"""
from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime, time
from pathlib import Path

import pandas as pd

from desk.agents.daycontext import DayContext, load_plan
from desk.agents.handoff import write_status
from desk.agents.llm import analyst_transport_from_env, trader_transport_from_env
from desk.agents.conductor import Conductor, MeshConfig, Trigger
from desk.agents.desk import set_fault_log
from desk.agents.mesh import Mesh
from desk.bars import BarBuilder
from desk.config import access_token, load_events, load_free_float_shares, load_groups, load_settings
from desk.board import Board
from desk.db import DeskDB
from desk.features.baseline import daily_baseline
from desk.features.moves import LOOKBACK_CAL_DAYS
from desk.history import SnapshotLog, history_sections
from desk.ideas import IdeaBook
from desk.marketdata import (ChainCache, QuoteBook, candles, data_health, intraday_5m, overlay_live,
                             previous_5m, seed_today, stale_limits)
from desk.regime import load_regime_config
from desk.runner import Desk
from desk.snapshot import Inputs
from desk.store import MarketState, TickLog
from desk.strategies import load_costs
from desk.upstox.client import UpstoxClient
from desk.upstox.feed import MarketFeed
from desk.clock import now_ist
from desk.upstox.instruments import download_master, resolve_universe
from desk.watches import Watches

log = logging.getLogger("run_desk")

EXIT_CHECK_S = 10
FEED_RESTART_S = 30          # a dead feed task is restarted after this long
REST_QUOTES_EVERY_S = 5      # while the feed is down, open legs are re-quoted over REST this often
# The feature clock builds one snapshot a minute, just after the feed's once-a-minute OI batch
# (around second 40 in the 2026-10-28 tick log).
FEATURE_FROM, FEATURE_UNTIL, FEATURE_SECOND = time(9, 16), time(15, 30), 45


def stocks_frame(state: MarketState, universe, cfg, shares: dict[str, float]) -> tuple[pd.DataFrame, str]:
    """Live constituent quotes with free-float weights; `shares` is read once at start (NIFTY_FF.xlsx)."""
    rows = []
    missing = []
    for r in universe.constituents.itertuples():
        t = state.get(r.instrument_key) or {}
        if t.get("ltp", 0) > 0 and t.get("prev_close", 0) > 0 and state.price_age_s(r.instrument_key) <= cfg["feed"].get("constituent_max_age_s", 300):
            rows.append({"symbol": r.trading_symbol, "ltp": t["ltp"], "prev_close": t["prev_close"],
                         "vwap": t.get("atp") or t["ltp"], "shares": shares[r.trading_symbol]})
        else:
            missing.append(r.trading_symbol)
    if missing or set(universe.constituents["trading_symbol"]) != set(shares):
        raise ValueError(f"Incomplete or stale constituent quotes: {sorted(missing)}")
    stocks = pd.DataFrame(rows)
    live_caps = stocks["shares"] * stocks["ltp"]
    previous_caps = stocks["shares"] * stocks["prev_close"]
    stocks["weight"] = 100 * live_caps / live_caps.sum()
    stocks["previous_weight"] = 100 * previous_caps / previous_caps.sum()
    return stocks, "LIVE_FREE_FLOAT"


async def main() -> None:
    cfg = load_settings()
    if cfg.get("mode") != "paper":
        raise RuntimeError("run_desk supports paper trading only")
    regime_cfg = load_regime_config()
    client = UpstoxClient(access_token())
    universe = resolve_universe(download_master(cfg["storage"]["dir"]), cfg)
    lot_size = universe.lot_size
    now = now_ist()
    spot0 = client.ltp([universe.index_key])[universe.index_key]
    fut = universe.futures.iloc[0]
    expiry = universe.option_expiries[0]
    fcfg = cfg["feed"]
    limits = stale_limits(cfg)
    groups = load_groups()
    # Read once per session: edits to the workbook or the events file need a restart.
    shares = load_free_float_shares()
    events = load_events(now.date())

    state = MarketState()
    ticks = TickLog(cfg["storage"]["dir"], cfg["storage"]["flush_every_s"])
    bars = BarBuilder()
    feed: MarketFeed | None = None

    def on_tick(t: dict) -> None:
        state.apply(t)
        ticks.append(t)
        bars.apply(t)

    def feed_live() -> bool:
        return feed is not None and feed.connected.is_set() and state.price_age_s(universe.index_key) <= limits["spot"]

    quotes = QuoteBook(state, feed_live)

    store = Path(cfg["storage"]["dir"])
    # Every agent reply that fails a check, whole, with its packet (desk.agents.desk.set_fault_log).
    set_fault_log(store / "desk" / "faults" / f"{now:%Y-%m-%d}.jsonl")
    snapshots = SnapshotLog(store / "desk" / "snapshots" / f"{now:%Y-%m-%d}.jsonl")
    if snapshots.items:
        log.info("restart: %d snapshots from earlier today reloaded", len(snapshots.items))

    def history(built, x: Inputs) -> dict:
        spot_today = x.spot_5m[pd.to_datetime(x.spot_5m["ts"]).dt.date == x.now.date()]
        return history_sections(snapshots, built.market, built.chain, bars, fut.instrument_key, spot_today, x.now)

    # Messages, threads and notebooks; the database survives a restart.
    db = DeskDB(store / "desk" / "desk.db")
    board = Board(db, now.date(), export_dir=store / "desk" / "board")

    plan = load_plan(store / "briefs", now.date())
    if plan is None:
        log.warning("no day plan for %s (run scripts.morning_brief before the open); trading without one", now.date())
    day = DayContext(store / "desk" / "trader_state" / f"{now:%Y-%m-%d}.json", now.date(), plan)
    trader = trader_transport_from_env()
    decide_within = float(getattr(trader, "deadline_s", None) or getattr(trader, "timeout_s", None)
                          or os.environ.get("DESK_TRADER_DEADLINE_S", "300"))
    # The strategist's trade ideas live in the desk database.
    ideas = IdeaBook.from_cfg(db, now.date(), cfg, board=board)
    costs = load_costs()
    desk = Desk(cfg, regime_cfg, costs, analyst_transport_from_env(), trader,
                quote=quotes, tick_age=state.quote_age_s, delta=lambda k: (state.get(k) or {}).get("greek_delta"),
                journal_dir=str(store / "journal"), state_path=str(store / "desk" / "state.json"), day=day,
                extra_sections=history, mesh=Mesh(board, snapshots), decide_within_s=decide_within,
                ideas=ideas)
    desk.quote_source = quotes.source
    if desk.restore(now.date()):
        log.info("restart: resumed today's P&L, daily stop and open positions from disk")
    conductor = Conductor(board, desk.mesh, Watches(db, now.date()), desk.analyst,
                          desk.trader, day, MeshConfig.from_cfg(cfg), journal_dir=store / "journal", ideas=ideas)

    def open_legs() -> set[str]:
        """Legs of open positions stay on the feed even after the strike window re-centres."""
        with desk.lock:
            return {l.instrument_key for p in desk.broker.open for l in p.cand.legs}

    # Restored before the feed starts, so resumed positions' legs are in the first subscription.
    feed = MarketFeed(client, universe, cfg, on_tick, pinned=open_legs)
    loop = asyncio.get_running_loop()
    feed_task = asyncio.create_task(feed.run(spot0))
    feed_started, feed_error = loop.time(), None
    await asyncio.wait_for(feed.connected.wait(), timeout=60)

    # Once per session, in worker threads so exit checks never wait on the network:
    # daily history, previous sessions' 5-minute candles, today's 1-minute candles so far
    # (the feed builds every minute after this), and the first option chain.
    spot_daily, vix_daily, prev_spot_5m, prev_fut_5m, move_history = await asyncio.gather(
        asyncio.to_thread(candles, client, universe.index_key, "days", 1, now, 400, False),
        asyncio.to_thread(candles, client, universe.vix_key, "days", 1, now, 400, False),
        asyncio.to_thread(previous_5m, client, universe.index_key, now),
        asyncio.to_thread(previous_5m, client, fut.instrument_key, now),
        asyncio.to_thread(previous_5m, client, universe.index_key, now, LOOKBACK_CAL_DAYS))
    # The session's fixed numbers (previous day, CPR, realised vol, VIX history, the future's
    # previous close and OI, the last sessions' normal move), computed once instead of every minute.
    baseline = daily_baseline(spot_daily, vix_daily, prev_fut_5m, move_history)
    if baseline.move_15_prior:
        log.info("normal 15-minute move over the last sessions: %.1f points", baseline.move_15_prior)
    else:
        log.warning("no candles for the normal move: stops and targets fall back on implied volatility")
    seed_keys = [universe.index_key, universe.vix_key, fut.instrument_key]
    seeded = await asyncio.to_thread(seed_today, client, bars, seed_keys)
    log.info("1-minute bars seeded from REST: %s", seeded)
    chains = ChainCache(lambda: client.option_chain(universe.index_key, f"{expiry:%Y-%m-%d}"))
    try:
        await asyncio.to_thread(chains.refresh)
    except Exception:
        log.exception("first option chain fetch failed; retrying in the background")

    async def every(seconds: float, fn, *args) -> None:
        """Run a blocking refresh in a worker thread every `seconds`; failures are logged and retried."""
        while True:
            await asyncio.sleep(seconds)
            try:
                await asyncio.to_thread(fn, *args)
            except Exception:
                log.exception("background refresh %s failed", getattr(fn, "__name__", fn))

    asyncio.create_task(every(fcfg.get("chain_refresh_s", 180), chains.refresh))
    asyncio.create_task(every(fcfg.get("reconcile_every_s", 300), seed_today, client, bars, seed_keys))
    log.info("desk up: lot %d, expiry %s, head trader has %.0fs to decide", lot_size, expiry, decide_within)

    def live_health(now: datetime) -> dict:
        chain, chain_age = chains.get()
        return data_health(state, bars, chain_age, now, universe.index_key, universe.vix_key, fut.instrument_key,
                           [k for k in chain["instrument_key"] if k in feed.subs.all_keys()] if chain is not None else [],
                           list(universe.constituents["instrument_key"]), limits)

    desk.execution_health = live_health

    def gather(now: datetime) -> Inputs:
        """Everything a snapshot needs, from memory only (no network)."""
        stocks, wsrc = stocks_frame(state, universe, cfg, shares)
        chain, chain_age = chains.get()
        if chain is None:
            raise RuntimeError("no option chain fetched yet")
        health = live_health(now)
        return Inputs(
            now=now,
            spot_5m=intraday_5m(prev_spot_5m, bars, universe.index_key, now),
            fut_5m=intraday_5m(prev_fut_5m, bars, fut.instrument_key, now),
            spot_daily=spot_daily, vix_daily=vix_daily,
            vix_now=float((state.get(universe.vix_key) or {}).get("ltp") or vix_daily["close"].iloc[-1]),
            chain=overlay_live(chain, state, limits["option_oi"]),
            expiry=datetime.combine(expiry, time()), fut_expiry=datetime.combine(fut.expiry_date, time()),
            stocks=stocks, weights_source=wsrc, events=events, groups=groups, health=health, baseline=baseline,
        )

    work_task: asyncio.Task | None = None
    opus_task: asyncio.Task | None = None
    snap_task: asyncio.Task | None = None
    rest_task: asyncio.Task | None = None

    def serve(trigger: Trigger, x: Inputs, built) -> None:
        """Ask the head trader now, or hold the reasons until the open request is answered."""
        nonlocal opus_task
        if opus_task is None or opus_task.done():
            opus_task = asyncio.create_task(opus_round(trigger, x, built))
        else:
            conductor.hold(trigger)

    async def snapshot(now: datetime) -> None:
        nonlocal work_task
        try:
            x = gather(now)
            built = await asyncio.to_thread(desk.prepare, x)
            sid = snapshots.append(now, built.market, built.flat)
            desk.observe_regime(built.regime.trend)
            log.debug("snapshot %s: %s", sid, built.market.get("DATA", {}).get("STATUS"))
        except Exception as exc:
            log.warning("snapshot %s skipped: %s", now.strftime("%H:%M"), exc)
            return
        try:
            events = await asyncio.to_thread(desk.track_ideas, built, x, lot_size, feed.subs.all_keys())
            for idea, ev in events:
                log.info("idea %s %s (%s %s)", idea.id, ev, idea.spec["thesis"], idea.spec["family"])
        except Exception:
            log.exception("ideas %s: tracking failed", now.strftime("%H:%M"))
        # Nothing open and no entry possible for the rest of today: the agents stand down.
        quiet = desk.done_for_the_day(now) and not desk.open_ids()
        try:
            obs = await asyncio.to_thread(conductor.observe, built.market, now, desk.open_ids(), quiet, built.flat)
        except Exception:
            log.exception("mesh minute %s: observe failed", now.strftime("%H:%M"))
            return
        if obs.fired:
            log.info("mesh %s: watches fired %s", now.strftime("%H:%M"), [w.id for w in obs.fired])
        position = conductor.position_trigger()
        if position:
            serve(position, x, built)
        if work_task is None or work_task.done():
            work_task = asyncio.create_task(mesh_work(now, x, built))

    async def mesh_work(now: datetime, x: Inputs, built) -> None:
        try:
            res = await asyncio.to_thread(conductor.work, built.market, now)
        except Exception:
            log.exception("mesh work %s failed", now.strftime("%H:%M"))
            return
        if res.woken:
            log.info("mesh %s: woke %s", now.strftime("%H:%M"), sorted(res.woken))
        if res.trigger:
            serve(res.trigger, x, built)

    async def opus_round(trigger: Trigger, x: Inputs, built) -> None:
        try:
            out = await asyncio.to_thread(desk.request, conductor, trigger, built, x, lot_size, feed.subs.all_keys(),
                                          now_ist)
            d = out.agents.decision
            log.info("request %s (%s): %s %s%s%s", x.now.strftime("%H:%M"), "; ".join(trigger.reasons),
                     d.action.value, d.candidate_id or "", f" refused: {out.blocked}" if out.blocked else "",
                     f" (no candidates: {out.entries})" if out.entries else "")
        except Exception:
            log.exception("head-trader request failed; desk stays in its current positions")

    async def rest_quotes(legs: set[str]) -> None:
        try:
            n = await asyncio.to_thread(quotes.refresh, client.quotes, sorted(legs))
            log.warning("feed down: %d of %d open legs quoted over REST", n, len(legs))
        except Exception as exc:
            log.error("feed down and REST quotes failed (exits run on the last feed quotes): %s", exc)

    # Exit checks run here every 10 seconds; snapshots, the mesh and head-trader requests run as
    # tasks alongside, so nothing waits on a model or the network.
    last_snap: datetime | None = None
    last_rest = 0.0
    while True:
        now = now_ist()
        # Feed supervision: a feed task that died (e.g. a refused token) is restarted.
        if feed_task.done():
            if feed_error is None:
                feed_error = repr(feed_task.exception()) if not feed_task.cancelled() else "cancelled"
                log.error("market feed stopped: %s; restarting in %ds", feed_error, FEED_RESTART_S)
            if loop.time() - feed_started >= FEED_RESTART_S:
                spot = (state.get(universe.index_key) or {}).get("ltp") or spot0
                feed_task, feed_started, feed_error = asyncio.create_task(feed.run(spot)), loop.time(), None
        legs = open_legs()
        if legs and any(state.quote_age_s(k) > quotes.rest_max_age_s for k in legs) and loop.time() - last_rest >= REST_QUOTES_EVERY_S \
                and (rest_task is None or rest_task.done()):
            last_rest = loop.time()
            rest_task = asyncio.create_task(rest_quotes(legs))
        spot = (state.get(universe.index_key) or {}).get("ltp")
        desk.manage_exits(now, spot)
        write_status({**desk.status(now), "feed": "LIVE" if feed_live() else f"DOWN {feed_error or ''}".strip(),
                      "quotes": quotes.source()})
        idle = all(t is None or t.done() for t in (snap_task, work_task, opus_task))
        if now.time() >= time(15, 20) and not desk.broker.open and idle:
            break
        minute = now.replace(second=0, microsecond=0)
        if (FEATURE_FROM <= now.time() <= FEATURE_UNTIL and now.second >= FEATURE_SECOND and minute != last_snap
                and (snap_task is None or snap_task.done())):
            last_snap = minute
            snap_task = asyncio.create_task(snapshot(now))
        await asyncio.sleep(EXIT_CHECK_S)

    ticks.flush()
    summary = desk.ideas_day(store / "desk" / "ideas", now_ist())
    for line in summary:
        log.info("ideas: %s", line)
    # The DESK_LOG the next mornings read: Python's facts, then the lead's lessons from them.
    closed = desk.status(now_ist())["closed"]
    day.close_day(closed, ideas=summary, calls=desk.mesh.calls(), plan=board.desk_plan())
    latest = desk._latest_snapshot
    lessons = await asyncio.to_thread(conductor.lessons, latest[1].market if latest else {}, now_ist(),
                                      day.state["eod"])
    if lessons:
        day.close_day(closed, ideas=summary, calls=desk.mesh.calls(), plan=board.desk_plan(), lessons=lessons)
        for line in lessons:
            log.info("lesson: %s", line)
    pnl = sum(p.pnl for p in desk.broker.closed)
    log.info("session done: %d trades, realised P&L %.0f", len(desk.broker.closed), pnl)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    asyncio.run(main())
