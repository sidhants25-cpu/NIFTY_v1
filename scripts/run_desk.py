"""Run the paper-trading desk for one session.

Usage:  python -m scripts.run_desk
Needs .env (UPSTOX_ACCESS_TOKEN, OpenCode Go settings). With the default
DESK_TRADER_BACKEND=interactive, keep a Claude Code session open in this folder
running `/loop 1m /desk-round` so each round gets a head-trader decision.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, time, timedelta
from functools import partial
from pathlib import Path

import pandas as pd
import yaml

from desk.agents.daycontext import DayContext, load_plan
from desk.agents.handoff import write_status
from desk.agents.llm import analyst_transport_from_env, trader_transport_from_env
from desk.agents.conductor import Conductor, MeshConfig, Trigger
from desk.agents.mesh import Mesh
from desk.bars import BarBuilder
from desk.config import ROOT, access_token, load_free_float_shares, load_settings
from desk.board import Board
from desk.history import SnapshotLog, history_sections
from desk.marketdata import (ChainCache, data_health, intraday_5m, overlay_live, previous_5m, seed_today,
                             stale_limits)
from desk.regime import load_regime_config
from desk.runner import CycleOutcome, Desk
from desk.snapshot import Inputs, build
from desk.store import MarketState, TickLog
from desk.strategies import load_costs
from desk.upstox.client import UpstoxClient
from desk.upstox.feed import MarketFeed
from desk.upstox.instruments import IST, download_master, resolve_universe
from desk.watches import Watches

log = logging.getLogger("run_desk")

FIRST_CYCLE, LAST_CYCLE, CYCLE_EVERY = time(9, 30), time(14, 30), timedelta(minutes=15)
EXIT_CHECK_S = 10
# The feature clock builds one snapshot a minute, just after the feed's once-a-minute OI batch
# (around second 40 in the 2026-10-28 tick log).
FEATURE_FROM, FEATURE_UNTIL, FEATURE_SECOND = time(9, 16), time(15, 30), 45


def cycle_times(day) -> list[datetime]:
    t = datetime.combine(day, FIRST_CYCLE)
    out = []
    while t.time() <= LAST_CYCLE:
        out.append(t)
        t += CYCLE_EVERY
    return out


def todays_events(now: datetime) -> list[dict]:
    with open(ROOT / "config" / "events.yaml") as fh:
        evs = yaml.safe_load(fh).get("events") or []
    return [e for e in evs if str(e["date"]) == now.date().isoformat()]


def load_groups() -> dict[str, list[str]]:
    """Constituent groups for BR.<GROUP> vs BR.REST (config/sectors.yaml)."""
    path = ROOT / "config" / "sectors.yaml"
    if not path.exists():
        return {}
    with open(path) as fh:
        return {k.upper(): list(v) for k, v in (yaml.safe_load(fh) or {}).items()}


def stocks_frame(state: MarketState, universe, cfg) -> tuple[pd.DataFrame, str]:
    shares = load_free_float_shares()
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
    regime_cfg = load_regime_config()
    client = UpstoxClient(access_token())
    universe = resolve_universe(download_master(cfg["storage"]["dir"]), cfg)
    lot_size = universe.lot_size
    now = datetime.now(IST).replace(tzinfo=None)
    spot0 = client.ltp([universe.index_key])[universe.index_key]
    fut = universe.futures.iloc[0]
    expiry = universe.option_expiries[0]
    fcfg = cfg["feed"]
    limits = stale_limits(cfg)
    groups = load_groups()

    state = MarketState()
    ticks = TickLog(cfg["storage"]["dir"], cfg["storage"]["flush_every_s"])
    bars = BarBuilder()

    def on_tick(t: dict) -> None:
        state.apply(t)
        ticks.append(t)
        bars.apply(t)

    def quote(key: str) -> tuple[float, float]:
        t = state.get(key) or {}
        return float(t.get("bid") or 0.0), float(t.get("ask") or 0.0)

    store = Path(cfg["storage"]["dir"])
    snapshots = SnapshotLog(store / "desk" / "snapshots" / f"{now:%Y-%m-%d}.jsonl")
    if snapshots.items:
        log.info("restart: %d snapshots from earlier today reloaded", len(snapshots.items))

    def history(built, x: Inputs) -> dict:
        spot_today = x.spot_5m[pd.to_datetime(x.spot_5m["ts"]).dt.date == x.now.date()]
        return history_sections(snapshots, built.market, built.chain, bars, fut.instrument_key, spot_today, x.now)

    # Messages, threads and notebooks; the database survives a restart.
    board = Board(store / "desk" / "desk.db", now.date(), export_dir=store / "desk" / "board")

    plan = load_plan(store / "briefs", now.date())
    if plan is None:
        log.warning("no day plan for %s (run scripts.morning_brief before the open); trading without one", now.date())
    day = DayContext(store / "desk" / "trader_state" / f"{now:%Y-%m-%d}.json", now.date(), plan)
    desk = Desk(cfg, regime_cfg, load_costs(), analyst_transport_from_env(), trader_transport_from_env(),
                quote=quote, tick_age=state.age_s, delta=lambda k: (state.get(k) or {}).get("greek_delta"),
                journal_dir=str(store / "journal"), state_path=str(store / "desk" / "state.json"), day=day,
                extra_sections=history, mesh=Mesh(board, snapshots))
    if desk.restore(now.date()):
        log.info("restart: resumed today's P&L, daily stop and open positions from disk")

    # Mesh desk: agents wake for a reason and the head trader is asked when something changed;
    # otherwise the 15-minute rounds.
    conductor = None
    if (cfg.get("mesh") or {}).get("enabled"):
        conductor = Conductor(board, desk.mesh, Watches(store / "desk" / "desk.db", now.date()), desk.analyst,
                              desk.trader, day, MeshConfig.from_cfg(cfg), journal_dir=store / "journal")
        log.info("mesh desk: specialists wake on watches, questions, changes and a heartbeat")

    def open_legs() -> set[str]:
        """Legs of open positions stay on the feed even after the strike window re-centres."""
        with desk.lock:
            return {l.instrument_key for p in desk.broker.open for l in p.cand.legs}

    # Restored before the feed starts, so resumed positions' legs are in the first subscription.
    feed = MarketFeed(client, universe, cfg, on_tick, pinned=open_legs)
    asyncio.create_task(feed.run(spot0))
    await asyncio.wait_for(feed.connected.wait(), timeout=60)

    # Once per session, in worker threads so exit checks never wait on the network:
    # daily history, previous sessions' 5-minute candles, today's 1-minute candles so far
    # (the feed builds every minute after this), and the first option chain.
    spot_daily, vix_daily, prev_spot_5m, prev_fut_5m = await asyncio.gather(
        asyncio.to_thread(client.historical_candles, universe.index_key, "days", 1,
                          (now - timedelta(days=1)).date(), (now - timedelta(days=400)).date()),
        asyncio.to_thread(client.historical_candles, universe.vix_key, "days", 1,
                          (now - timedelta(days=1)).date(), (now - timedelta(days=400)).date()),
        asyncio.to_thread(previous_5m, client, universe.index_key, now),
        asyncio.to_thread(previous_5m, client, fut.instrument_key, now))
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

    pending = [] if conductor else [t for t in cycle_times(now.date()) if t > now]
    log.info("desk up: lot %d, expiry %s, %s", lot_size, expiry,
             "mesh mode" if conductor else f"{len(pending)} cycles left today")

    def gather(now: datetime) -> Inputs:
        """Everything a snapshot needs, from memory only (no network)."""
        stocks, wsrc = stocks_frame(state, universe, cfg)
        chain, chain_age = chains.get()
        if chain is None:
            raise RuntimeError("no option chain fetched yet")
        streamed = feed.subs.all_keys()
        health = data_health(state, bars, chain_age, now, universe.index_key, universe.vix_key, fut.instrument_key,
                             [k for k in chain["instrument_key"] if k in streamed],
                             list(universe.constituents["instrument_key"]), limits)
        return Inputs(
            now=now,
            spot_5m=intraday_5m(prev_spot_5m, bars, universe.index_key, now),
            fut_5m=intraday_5m(prev_fut_5m, bars, fut.instrument_key, now),
            spot_daily=spot_daily, vix_daily=vix_daily,
            vix_now=float((state.get(universe.vix_key) or {}).get("ltp") or vix_daily["close"].iloc[-1]),
            chain=overlay_live(chain, state, limits["option_oi"]),
            expiry=datetime.combine(expiry, time()), fut_expiry=datetime.combine(fut.expiry_date, time()),
            stocks=stocks, weights_source=wsrc, events=todays_events(now), groups=groups, health=health,
        )

    def open_ids() -> set[str]:
        with desk.lock:
            return {p.cand.candidate_id for p in desk.broker.open}

    async def snapshot(now: datetime) -> None:
        try:
            x = gather(now)
            # The mesh desk's minute is a full packet (history, plan levels, scenarios); the
            # rounds desk only logs the features.
            built = await asyncio.to_thread(desk.prepare if conductor else partial(build, regime_cfg=regime_cfg), x)
            sid = snapshots.append(now, built.market)
            desk.observe_regime(built.regime.trend)
            log.debug("snapshot %s: %s", sid, built.market.get("DATA", {}).get("STATUS"))
        except Exception as exc:
            log.warning("snapshot %s skipped: %s", now.strftime("%H:%M"), exc)
            return
        nonlocal tick_task
        if conductor and (tick_task is None or tick_task.done()):
            tick_task = asyncio.create_task(mesh_minute(now, x, built))

    async def mesh_minute(now: datetime, x: Inputs, built) -> None:
        nonlocal opus_task
        try:
            res = await asyncio.to_thread(conductor.tick, built.market, now, open_ids())
        except Exception:
            log.exception("mesh minute %s failed", now.strftime("%H:%M"))
            return
        if res.woken or res.fired:
            log.info("mesh %s: woke %s, watches fired %s", now.strftime("%H:%M"), sorted(res.woken),
                     [w.id for w in res.fired])
        if res.trigger:
            if opus_task is None or opus_task.done():
                opus_task = asyncio.create_task(opus_round(res.trigger, now, x, built))
            else:
                conductor.hold(res.trigger)

    async def opus_round(trigger: Trigger, now: datetime, x: Inputs, built) -> None:
        try:
            cands, ok = await asyncio.to_thread(desk.offer, built, x, lot_size, feed.subs.all_keys())
            rows = [c.table_row() for c in ok]
            agents = await asyncio.to_thread(conductor.decide, trigger, built.market, rows, open_ids(), now)
            out = CycleOutcome(built, cands, agents)
            exec_now = datetime.now(IST).replace(tzinfo=None)
            d = agents.decision
            await asyncio.to_thread(desk.execute, out, ok, exec_now, built, conductor.coverage(exec_now),
                                    conductor.fits_off(d))
            if out.entered:
                conductor.position_watches(d, out.entered.cand.candidate_id, built.market, exec_now)
            log.info("request %s (%s): %s %s%s", now.strftime("%H:%M"), "; ".join(trigger.reasons), d.action.value,
                     d.candidate_id or "", f" refused: {out.blocked}" if out.blocked else "")
        except Exception:
            log.exception("head-trader request failed; desk stays in its current positions")

    async def run_round(now: datetime) -> None:
        try:
            x = gather(now)
            streamable = feed.subs.all_keys()
            out = await asyncio.to_thread(desk.decision_cycle, x, lot_size, streamable)
            r = out.built.regime
            log.info("cycle %s: %s/%s/%s -> %s %s", now.strftime("%H:%M"), r.trend.value, r.vol.value,
                     r.positioning.value, out.agents.decision.action.value, out.agents.decision.candidate_id or "")
        except Exception:
            log.exception("decision cycle failed; desk stays in its current positions")

    # A round can wait minutes for the head trader, so it runs as a task and this loop
    # keeps marking positions and firing stops meanwhile. One round at a time; the feature
    # clock runs alongside it.
    cycle_task: asyncio.Task | None = None
    tick_task: asyncio.Task | None = None
    opus_task: asyncio.Task | None = None
    snap_task: asyncio.Task | None = None
    last_snap: datetime | None = None
    while True:
        now = datetime.now(IST).replace(tzinfo=None)
        spot = (state.get(universe.index_key) or {}).get("ltp")
        desk.manage_exits(now, spot)
        write_status(desk.status(now))
        idle = all(t is None or t.done() for t in (cycle_task, tick_task, opus_task))
        if now.time() >= time(15, 20) and not desk.broker.open and idle:
            break
        minute = now.replace(second=0, microsecond=0)
        if (FEATURE_FROM <= now.time() <= FEATURE_UNTIL and now.second >= FEATURE_SECOND and minute != last_snap
                and (snap_task is None or snap_task.done())):
            last_snap = minute
            snap_task = asyncio.create_task(snapshot(now))
        if pending and now >= pending[0] and idle:
            pending.pop(0)
            cycle_task = asyncio.create_task(run_round(now))
        await asyncio.sleep(EXIT_CHECK_S)

    ticks.flush()
    day.close_day(desk.status(datetime.now(IST).replace(tzinfo=None))["closed"])
    pnl = sum(p.pnl for p in desk.broker.closed)
    log.info("session done: %d trades, realised P&L %.0f", len(desk.broker.closed), pnl)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    asyncio.run(main())
