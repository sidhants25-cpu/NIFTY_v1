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
from pathlib import Path

import pandas as pd
import yaml

from desk.agents.daycontext import DayContext, load_plan
from desk.agents.handoff import write_status
from desk.agents.llm import analyst_transport_from_env, trader_transport_from_env
from desk.config import ROOT, access_token, load_free_float_shares, load_settings
from desk.regime import load_regime_config
from desk.runner import Desk
from desk.snapshot import Inputs
from desk.store import MarketState, TickLog
from desk.strategies import load_costs
from desk.upstox.client import UpstoxClient
from desk.upstox.feed import MarketFeed
from desk.upstox.instruments import IST, download_master, resolve_universe

log = logging.getLogger("run_desk")

FIRST_CYCLE, LAST_CYCLE, CYCLE_EVERY = time(9, 30), time(14, 30), timedelta(minutes=15)
EXIT_CHECK_S = 10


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


def five_min(client: UpstoxClient, key: str, now: datetime) -> pd.DataFrame:
    hist = client.historical_candles(key, "minutes", 5, (now - timedelta(days=1)).date(),
                                     (now - timedelta(days=7)).date())
    today = client.intraday_candles(key, "minutes", 5)
    return pd.concat([hist, today]).drop_duplicates("ts").sort_values("ts").reset_index(drop=True)


def with_live_quotes(chain: pd.DataFrame, state: MarketState) -> pd.DataFrame:
    """Overlay the newest feed bid/ask/ltp on the REST chain, so local IV uses the latest prices."""
    chain = chain.copy()
    for i, key in chain["instrument_key"].items():
        t = state.get(key) or {}
        for col in ("bid", "ask", "ltp"):
            if t.get(col):
                chain.at[i, col] = t[col]
    return chain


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
    client = UpstoxClient(access_token())
    universe = resolve_universe(download_master(cfg["storage"]["dir"]), cfg)
    lot_size = universe.lot_size
    now = datetime.now(IST).replace(tzinfo=None)
    spot0 = client.ltp([universe.index_key])[universe.index_key]

    state = MarketState()
    ticks = TickLog(cfg["storage"]["dir"], cfg["storage"]["flush_every_s"])

    def on_tick(t: dict) -> None:
        state.apply(t)
        ticks.append(t)

    def quote(key: str) -> tuple[float, float]:
        t = state.get(key) or {}
        return float(t.get("bid") or 0.0), float(t.get("ask") or 0.0)

    store = Path(cfg["storage"]["dir"])
    plan = load_plan(store / "briefs", now.date())
    if plan is None:
        log.warning("no day plan for %s (run scripts.morning_brief before the open); trading without one", now.date())
    day = DayContext(store / "desk" / "trader_state" / f"{now:%Y-%m-%d}.json", now.date(), plan)
    desk = Desk(cfg, load_regime_config(), load_costs(), analyst_transport_from_env(), trader_transport_from_env(),
                quote=quote, tick_age=state.age_s, delta=lambda k: (state.get(k) or {}).get("greek_delta"),
                journal_dir=str(Path(cfg["storage"]["dir"]) / "journal"),
                state_path=str(Path(cfg["storage"]["dir"]) / "desk" / "state.json"), day=day)
    if desk.restore(now.date()):
        log.info("restart: resumed today's P&L, daily stop and open positions from disk")

    def open_legs() -> set[str]:
        """Legs of open positions stay on the feed even after the strike window re-centres."""
        with desk.lock:
            return {l.instrument_key for p in desk.broker.open for l in p.cand.legs}

    # Restored before the feed starts, so resumed positions' legs are in the first subscription.
    feed = MarketFeed(client, universe, cfg, on_tick, pinned=open_legs)
    asyncio.create_task(feed.run(spot0))
    await asyncio.wait_for(feed.connected.wait(), timeout=60)

    # Daily history once per session (completed sessions only).
    spot_daily = client.historical_candles(universe.index_key, "days", 1, (now - timedelta(days=1)).date(),
                                           (now - timedelta(days=400)).date())
    vix_daily = client.historical_candles(universe.vix_key, "days", 1, (now - timedelta(days=1)).date(),
                                          (now - timedelta(days=400)).date())
    fut = universe.futures.iloc[0]
    expiry = universe.option_expiries[0]
    pending = [t for t in cycle_times(now.date()) if t > now]
    log.info("desk up: lot %d, expiry %s, %d cycles left today", lot_size, expiry, len(pending))

    async def run_round(now: datetime) -> None:
        try:
            stocks, wsrc = stocks_frame(state, universe, cfg)
            x = Inputs(
                now=now,
                spot_5m=five_min(client, universe.index_key, now),
                fut_5m=five_min(client, fut.instrument_key, now),
                spot_daily=spot_daily, vix_daily=vix_daily,
                vix_now=float((state.get(universe.vix_key) or {}).get("ltp") or vix_daily["close"].iloc[-1]),
                chain=with_live_quotes(client.option_chain(universe.index_key, f"{expiry:%Y-%m-%d}"), state),
                expiry=datetime.combine(expiry, time()), fut_expiry=datetime.combine(fut.expiry_date, time()),
                stocks=stocks, weights_source=wsrc, events=todays_events(now),
            )
            streamable = feed.subs.all_keys()
            out = await asyncio.to_thread(desk.decision_cycle, x, lot_size, streamable)
            r = out.built.regime
            log.info("cycle %s: %s/%s/%s -> %s %s", now.strftime("%H:%M"), r.trend.value, r.vol.value,
                     r.positioning.value, out.agents.decision.action.value, out.agents.decision.candidate_id or "")
        except Exception:
            log.exception("decision cycle failed; desk stays in its current positions")

    # A round can wait minutes for the head trader, so it runs as a task and this loop
    # keeps marking positions and firing stops meanwhile. One round at a time.
    cycle_task: asyncio.Task | None = None
    while True:
        now = datetime.now(IST).replace(tzinfo=None)
        spot = (state.get(universe.index_key) or {}).get("ltp")
        desk.manage_exits(now, spot)
        write_status(desk.status(now))
        idle = cycle_task is None or cycle_task.done()
        if now.time() >= time(15, 20) and not desk.broker.open and idle:
            break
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
